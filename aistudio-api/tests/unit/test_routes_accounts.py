"""Tests for accounts routes, cache isolation headers, and /api/accounts prefix."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from aistudio_api.api.app import app
from aistudio_api.api.state import runtime_state
from aistudio_api.application.account_rotator import AccountRotator, AccountStats
from aistudio_api.config import settings
from aistudio_api.application.account_service import AccountService
from aistudio_api.domain.errors import RequestError, SessionExpiredError, UsageLimitExceeded
from aistudio_api.infrastructure.account.account_store import AccountMeta, AccountStore
from aistudio_api.infrastructure.gateway.session import GatewaySession


@pytest.fixture(autouse=True)
def setup_mock_account_service():
    mock_svc = MagicMock(spec=AccountService)
    sample_acc = AccountMeta(
        id="acc_1",
        name="Test Account 1",
        email="test1@gmail.com",
        created_at="2026-10-17T00:00:00Z",
        last_used=None,
        auth_user="0",
        cookie_id="cookie_1",
    )
    mock_svc.list_accounts.return_value = [sample_acc]
    mock_svc.get_active_account.return_value = sample_acc

    orig = runtime_state.account_service
    runtime_state.account_service = mock_svc
    try:
        yield mock_svc
    finally:
        runtime_state.account_service = orig


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


@pytest.mark.asyncio
async def test_accounts_html_navigation_headers():
    """Verify that visiting /accounts as HTML returns the SPA HTML with cache isolation headers."""
    async with _client() as client:
        for path in ("/accounts", "/accounts/"):
            resp = await client.get(
                path, headers={"Accept": "text/html,application/xhtml+xml"}
            )
            assert resp.status_code == 200
            assert "<!DOCTYPE html>" in resp.text
            assert "text/html" in resp.headers.get("Content-Type", "")
            assert "Accept" in resp.headers.get("Vary", "")
            assert "no-store" in resp.headers.get("Cache-Control", "")


@pytest.mark.asyncio
async def test_accounts_json_api_headers():
    """Verify that calling /accounts with Accept: application/json returns JSON with cache isolation headers."""
    async with _client() as client:
        resp = await client.get("/accounts", headers={"Accept": "application/json"})
        assert resp.status_code == 200
        assert "application/json" in resp.headers.get("Content-Type", "")
        assert "Accept" in resp.headers.get("Vary", "")
        assert "no-store" in resp.headers.get("Cache-Control", "")
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["id"] == "acc_1"


@pytest.mark.asyncio
async def test_api_accounts_endpoint_headers():
    """Verify that the dedicated /api/accounts endpoint returns JSON with cache isolation headers."""
    async with _client() as client:
        for path in ("/api/accounts", "/api/accounts/"):
            resp = await client.get(path, headers={"Accept": "application/json"})
            assert resp.status_code == 200
            assert "application/json" in resp.headers.get("Content-Type", "")
            assert "Accept" in resp.headers.get("Vary", "")
            assert "no-store" in resp.headers.get("Cache-Control", "")
            payload = resp.json()
            assert payload["region_emergency_stop"] is False
            data = payload["accounts"]
            assert data[0]["health_state"] == "healthy"
            assert data[0]["last_auth_verified_at"] == 0.0
            assert isinstance(data, list)
            assert len(data) == 1
            assert data[0]["id"] == "acc_1"


def test_auth_history_survives_errors_and_old_state():
    stats = AccountStats.from_dict({"account_id": "acc_1", "last_used": 12})
    assert stats.last_auth_verified_at == stats.last_success_ts == 0.0
    stats.record_success("m")
    verified = stats.last_auth_verified_at
    assert verified == stats.last_success_ts > 0
    stats.record_error("m")
    stats.record_session_expired("m", reason="登录态已失效")
    restored = AccountStats.from_dict(stats.to_dict())
    assert restored.last_auth_verified_at == restored.last_success_ts == verified
    assert restored.session_expired_reason == "登录态已失效"
    restored.clear_cooldown(clear_auth_flags=True)
    assert not restored.session_expired and not restored.session_expired_reason


def test_standby_does_not_update_auth_history(monkeypatch, setup_mock_account_service):
    monkeypatch.setenv("EGG_PEER_ROLE", "standby")
    write = MagicMock()
    monkeypatch.setattr("aistudio_api.application.account_rotator.atomic_write_json", write)
    rotator = AccountRotator(setup_mock_account_service)
    rotator.mark_auth_verified("acc_1", ts=123.5)
    rotator.record_session_expired("acc_1")
    rotator.record_success("acc_1")
    rotator.save_state()
    stats = rotator.get_account_stats("acc_1")
    assert stats.last_auth_verified_at == 0.0 and not stats.session_expired
    write.assert_not_called()


@pytest.mark.asyncio
async def test_auth_history_persisted_and_exposed(monkeypatch, setup_mock_account_service):
    monkeypatch.setenv("EGG_PEER_ROLE", "primary")
    monkeypatch.setattr(settings, "persist_rotator", True)
    rotator = AccountRotator(setup_mock_account_service)
    rotator.mark_auth_verified("acc_1", ts=123.5)
    rotator.mark_auth_verified("acc_1", ts=122.0)
    assert rotator.get_account_stats("acc_1").total_requests == 0
    rotator.record_session_expired("acc_1", reason="登录态已失效")
    monkeypatch.setattr(runtime_state, "rotator", AccountRotator(setup_mock_account_service))
    async with _client() as client:
        rotation = (await client.get("/rotation")).json()["accounts"]["acc_1"]
        account = (await client.get("/api/accounts")).json()["accounts"][0]
    for row in (rotation, account):
        assert row["last_auth_verified_at"] == 123.5
        assert row["last_success_ts"] == 0.0
        assert row["health_state"] == "session_expired"
        assert row["session_expired_reason"] == "登录态已失效"


@pytest.mark.asyncio
async def test_api_accounts_and_legacy_accounts_parity():
    """Verify that /api/accounts and /accounts share account metadata for JSON clients."""
    async with _client() as client:
        resp_legacy = await client.get(
            "/accounts", headers={"Accept": "application/json"}
        )
        resp_api = await client.get(
            "/api/accounts", headers={"Accept": "application/json"}
        )
        assert resp_legacy.status_code == 200
        assert resp_api.status_code == 200
        legacy = resp_legacy.json()
        rows = resp_api.json()["accounts"]
        assert len(legacy) == len(rows) == 1
        assert legacy[0].items() <= rows[0].items()


@pytest.mark.asyncio
async def test_issue_5_cache_isolation_regression():
    """Regression test for Issue #5:
    Ensure that a client requesting HTML followed by JSON (or vice-versa) receives distinct
    content types and both responses carry Vary: Accept and Cache-Control: no-store headers.
    """
    async with _client() as client:
        html_resp = await client.get("/accounts", headers={"Accept": "text/html"})
        assert html_resp.status_code == 200
        assert "<!DOCTYPE html>" in html_resp.text
        assert "Accept" in html_resp.headers.get("Vary", "")
        assert "no-store" in html_resp.headers.get("Cache-Control", "")

        json_resp = await client.get(
            "/accounts", headers={"Accept": "application/json"}
        )
        assert json_resp.status_code == 200
        assert "application/json" in json_resp.headers.get("Content-Type", "")
        assert "Accept" in json_resp.headers.get("Vary", "")
        assert "no-store" in json_resp.headers.get("Cache-Control", "")
        assert isinstance(json_resp.json(), list)


@pytest.mark.asyncio
async def test_api_accounts_active_endpoint():
    """Verify subroutes under /api/accounts like /api/accounts/active work."""
    async with _client() as client:
        resp = await client.get(
            "/api/accounts/active", headers={"Accept": "application/json"}
        )
        assert resp.status_code == 200
        assert "Accept" in resp.headers.get("Vary", "")
        assert "no-store" in resp.headers.get("Cache-Control", "")
        data = resp.json()
        assert data["id"] == "acc_1"


async def _prepare_account_handoff(tmp_path, monkeypatch, *, with_backup=True):
    """使用真实注册表与网关会话，保留两者不同步时的回归检测能力。"""
    store = AccountStore(accounts_dir=tmp_path / "accounts")
    service = AccountService(store)
    active = service.save_account_from_cookies(
        name="当前账号",
        email="active@example.test",
        storage_state={"cookies": [{"name": "SID", "value": "active-cookie"}]},
        cookie_id="generation-active",
        group="active-group",
    )
    backup = (
        service.save_account_from_cookies(
            name="备用账号",
            email="backup@example.test",
            storage_state={"cookies": [{"name": "SID", "value": "backup-cookie"}]},
            cookie_id="generation-backup",
            group="backup-group",
        )
        if with_backup
        else None
    )
    session = GatewaySession()
    await service.activate_account(active.id, session)
    client = MagicMock()
    client.session = session
    monkeypatch.setattr(runtime_state, "account_service", service)
    monkeypatch.setattr(runtime_state, "rotator", AccountRotator(store))
    monkeypatch.setattr(runtime_state, "client", client)
    return service, session, active, backup


@pytest.mark.asyncio
@pytest.mark.parametrize("disable_group", [False, True])
async def test_disabling_active_account_hands_session_to_backup(
    tmp_path, monkeypatch, disable_group
):
    """单账号和分组禁用完成后，后续请求必须取得备用账号的实际凭据。"""
    service, session, active, backup = await _prepare_account_handoff(
        tmp_path, monkeypatch
    )
    assert backup is not None
    path = (
        "/api/accounts/groups/active-group/toggle"
        if disable_group
        else f"/api/accounts/{active.id}/toggle"
    )
    async with _client() as client:
        response = await client.post(path, json={"enabled": False})

    assert response.status_code == 200
    current = service.get_active_account()
    assert current is not None and current.id == backup.id
    context = await session.ensure_ready()
    assert context.auth_file == str(service.get_account_auth_path(backup.id))
    assert context.cookie_id == backup.cookie_id
    assert context.cookies["SID"] == "backup-cookie"


@pytest.mark.asyncio
async def test_disabling_last_account_clears_ready_session(tmp_path, monkeypatch):
    """最后一个账号禁用后，不得让已有会话继续提供被禁用账号的凭据。"""
    service, session, active, _ = await _prepare_account_handoff(
        tmp_path, monkeypatch, with_backup=False
    )
    async with _client() as client:
        response = await client.post(
            f"/api/accounts/{active.id}/toggle", json={"enabled": False}
        )

    assert response.status_code == 200
    assert service.get_active_account() is None
    assert session.is_ready is False
    assert session.active_context is None or not session.active_context.is_usable()


@pytest.mark.asyncio
async def test_disabling_inactive_account_preserves_active_context(
    tmp_path, monkeypatch
):
    """停用备用账号时保留仍启用的活跃会话，避免无关请求被重新绑定。"""
    service, session, active, backup = await _prepare_account_handoff(
        tmp_path, monkeypatch
    )
    assert backup is not None
    original_context = session.active_context
    async with _client() as client:
        response = await client.post(
            f"/api/accounts/{backup.id}/toggle", json={"enabled": False}
        )

    assert response.status_code == 200
    current = service.get_active_account()
    assert current is not None and current.id == active.id
    assert session.active_context is original_context


@pytest.fixture
def pong_client(monkeypatch, setup_mock_account_service):
    monkeypatch.setenv("EGG_PEER_ROLE", "primary")
    monkeypatch.setattr(settings, "persist_rotator", False)
    service = setup_mock_account_service
    first = service.list_accounts.return_value[0]
    accounts = [first, replace(first, id="acc_2"), replace(first, id="off", enabled=False)]
    service.list_accounts.return_value = accounts
    service.get_account.side_effect = {a.id: a for a in accounts}.get
    service.get_account_auth_path.return_value = "dummy.json"
    service.is_cookie_generation_current.return_value = True
    monkeypatch.setattr(
        "aistudio_api.api.routes_accounts.load_cookies_from_auth_file",
        lambda path: {"SID": "test"},
    )
    client = AsyncMock()
    client.generate_content.return_value = MagicMock(text="PONG")
    monkeypatch.setattr(runtime_state, "client", client)
    monkeypatch.setattr(runtime_state, "rotator", AccountRotator(service))
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["healthy", "session_expired", "verification_required", "cooldown"])
async def test_probe_pong_success(pong_client, state):
    rotator = runtime_state.rotator
    model = "gemini-3.1-pro-preview"
    rotator.record_success("acc_1", model, usage={"total_tokens": 10})
    stats = rotator.get_account_stats("acc_1")
    stats.last_auth_verified_at = 123.0
    if state == "session_expired":
        rotator.record_session_expired("acc_1", model, reason="expired")
    elif state == "verification_required":
        rotator.record_verification_required("acc_1", "verify")
    elif state == "cooldown":
        rotator.record_rate_limited("acc_1", model, reset_seconds=600)
    before = rotator.get_account_rows()["acc_1"]
    assert before["health_state"] == state
    reply = "Sure, PoNg." if state == "healthy" else ' "PoNg!"\n'
    pong_client.generate_content.return_value.text = reply
    async with _client() as client:
        response = await client.post("/api/accounts/acc_1/probe-pong")
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is True and result["status_code"] == 200
    assert result["reply"] == reply.strip()
    assert result["health_state"] == "healthy"
    assert stats.last_auth_verified_at > 123.0
    assert not stats.session_expired_reason
    after = rotator.get_account_rows()["acc_1"]
    assert after["today_total_requests"] == before["today_total_requests"] > 0
    assert after["today_total_tokens"] == before["today_total_tokens"]
    pong_client.prepare_request.assert_awaited_once()
    assert pong_client.prepare_request.await_args.kwargs["max_tokens"] == 512
    pong_client.generate_content.assert_awaited_once()


@pytest.mark.asyncio
async def test_probe_pong_rejects_missing_pong(pong_client):
    pong_client.generate_content.return_value.text = "Sure, PING."
    async with _client() as client:
        result = (await client.post("/api/accounts/acc_1/probe-pong")).json()
    assert result["ok"] is False
    assert result["error"] == "测活未收到预期回复 PONG"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RequestError(401), SessionExpiredError("expired")])
async def test_probe_pong_session_expired(pong_client, error):
    pong_client.generate_content.side_effect = error
    async with _client() as client:
        result = (await client.post("/api/accounts/acc_1/probe-pong")).json()
    assert result["ok"] is False and result["status_code"] == 401
    assert result["health_state"] == "session_expired"
    stats = runtime_state.rotator.get_account_stats("acc_1")
    assert stats.session_expired
    assert stats.session_expired_reason == "一键真推理测活发现登录态已失效"
    assert stats.last_auth_verified_at == 0
    pong_client.generate_content.assert_awaited_once()


@pytest.mark.asyncio
async def test_probe_pong_rate_limited(pong_client):
    pong_client.generate_content.side_effect = UsageLimitExceeded("Quota resets in 10 minutes")
    async with _client() as client:
        result = (await client.post("/api/accounts/acc_1/probe-pong")).json()
    assert result["ok"] is False and result["status_code"] == 429
    assert result["health_state"] == "cooldown"
    assert runtime_state.rotator.get_account_stats("acc_1").total_rate_limited == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ids", [["acc_2"], None])
async def test_probe_pong_batch(pong_client, ids):
    kwargs = {"json": {"account_ids": ids}} if ids is not None else {}
    async with _client() as client:
        response = await client.post("/api/accounts/probe-pong", **kwargs)
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    expected = ids if ids is not None else ["acc_1", "acc_2"]
    assert [row["account_id"] for row in data["results"]] == expected
    assert pong_client.generate_content.await_count == len(expected)
