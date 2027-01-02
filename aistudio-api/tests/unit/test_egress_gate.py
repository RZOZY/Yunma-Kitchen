"""Offline checks at the last API boundary before Google RPCs."""

import json
import time
from unittest.mock import AsyncMock, Mock

import pytest

from aistudio_api.api.app import run_idle_auth_probe_once
from aistudio_api.domain.errors import RequestError
from aistudio_api.infrastructure.account import account_store
from aistudio_api.infrastructure.gateway.client import AIStudioClient, PreparedRequest
from aistudio_api.infrastructure.gateway.model_discovery import ModelDiscoveryService


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    path = tmp_path / "mihomo" / "egress_gate.json"
    path.parent.mkdir()

    def publish(blocked):
        verified = 0 if blocked else time.time()
        path.write_bytes(json.dumps({
            "decision": "block" if blocked else "allow",
            "blocked": blocked, "config_blocked": False,
            "last_verified_at": verified, "valid_until": verified + 120 if verified else 0,
        }).encode())

    publish(True)
    return publish


@pytest.mark.asyncio
async def test_blocked_replay_stream_and_count_never_dispatch(gate):
    client = AIStudioClient()
    client._session = AsyncMock()
    client._streaming_gateway = Mock()
    prepared = PreparedRequest(url="https://example.invalid", headers={}, body="[]")
    with pytest.raises(RequestError, match="egress_blocked"):
        await client.generate_content(prepared=prepared)
    with pytest.raises(RequestError, match="egress_blocked"):
        await anext(client.stream_generate_content(prepared=prepared))
    with pytest.raises(RequestError, match="egress_blocked"):
        await client.count_tokens(contents=[])
    assert not prepared.rpc_dispatched and not client._session.mock_calls
    client._streaming_gateway.stream_chat.assert_not_called()


@pytest.mark.asyncio
async def test_blocked_idle_probe_skips_accounts(gate, monkeypatch):
    monkeypatch.setattr(account_store, "is_primary_write_allowed", lambda: True)
    store, rotator = Mock(), Mock()
    await run_idle_auth_probe_once(store, rotator)
    assert not store.mock_calls and not rotator.mock_calls


@pytest.mark.asyncio
async def test_discovery_serves_snapshot_and_rechecks_before_quota(gate):
    discovery = ModelDiscoveryService()
    models = [{"id": "gemini-helium", "displayName": "cached"}]
    discovery._cached_models = models
    discovery._fetch_quota_models_via_http = AsyncMock()

    async def list_models(*args, **kwargs):
        gate(True)
        return models

    discovery._fetch_via_http = AsyncMock(side_effect=list_models)
    assert "gemini-helium" in discovery.hot_models()
    assert discovery._refresh_task is None
    kwargs = {"force_refresh": True, "cookies": {"SID": "offline"}, "expected_cookie_id": "v1"}
    assert await discovery.get_models(**kwargs) == models
    discovery._fetch_via_http.assert_not_awaited()
    gate(False)
    assert await discovery.get_models(**kwargs) == models
    discovery._fetch_via_http.assert_awaited_once()
    discovery._fetch_quota_models_via_http.assert_not_awaited()
