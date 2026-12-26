"""Tests for system and configuration routes."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import yaml
from fastapi import HTTPException

from aistudio_api.api.app import app
from aistudio_api.application import api_service_gemini as gemini
from aistudio_api.infrastructure.gateway import model_defaults


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


@pytest.mark.asyncio
async def test_health_endpoint():
    async with _client() as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"


@pytest.mark.asyncio
async def test_auth_check_endpoint():
    async with _client() as client:
        resp = await client.get("/auth/check")
        assert resp.status_code == 200
        data = resp.json()
        assert "auth_enabled" in data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/login",
        "/accounts",
        "/accounts/",
        "/requests",
        "/settings",
        "/static/index.html",
        "/assets/index-C1oyfx8-.js",
        "/docs",
        "/redoc",
        "/openapi.json",
    ],
)
async def test_headless_routes_return_json_404(path):
    async with _client() as client:
        resp = await client.get(path, headers={"Accept": "text/html"})
        assert resp.status_code == 404
        assert resp.headers["content-type"] == "application/json"
        assert resp.json() == {"detail": "Not Found"}


@pytest.mark.asyncio
async def test_get_config_endpoint():
    async with _client() as client:
        resp = await client.get("/config")
        assert resp.status_code == 200
        data = resp.json()
        assert "port" in data
        assert data["signer_mode"] == "local_ipc"
        assert "signer_ready" in data
        assert "yaml_content" in data

        removed = await client.get("/config/signer-servers")
        assert removed.status_code == 404


@pytest.mark.asyncio
async def test_update_config_yaml_validation():
    async with _client() as client:
        resp = await client.put(
            "/config/yaml", json={"yaml_content": "invalid: [yaml: broken"}
        )
        assert resp.status_code == 400

        resp_non_dict = await client.put(
            "/config/yaml", json={"yaml_content": "- item1\n- item2"}
        )
        assert resp_non_dict.status_code == 400


@pytest.mark.asyncio
async def test_rotation_status_and_clear_cooldown(monkeypatch):
    from unittest.mock import MagicMock

    from aistudio_api.api.state import runtime_state
    from aistudio_api.application.account_rotator import AccountRotator

    mock_rotator = MagicMock(spec=AccountRotator)
    rows = {"acc_1": {"requests": 1, "last_auth_verified_at": 123.5}}
    mock_rotator.get_rotation_snapshot.return_value = {"accounts": rows}

    monkeypatch.setattr(runtime_state, "rotator", mock_rotator)
    async with _client() as client:
        resp = await client.get("/rotation")
        assert resp.status_code == 200
        data = resp.json()
        assert data["mode"] == "sticky"
        assert data["accounts"] == rows

        resp_clear = await client.post(
            "/rotation/clear-cooldown", json={"account_id": "acc_1"}
        )
        assert resp_clear.status_code == 200
        assert resp_clear.json()["accounts"] == rows
        mock_rotator.clear_cooldown.assert_called_once_with("acc_1", model=None)


@pytest.mark.asyncio
async def test_get_config_defaults_and_yaml_section_validation():
    async with _client() as client:
        resp = await client.get("/config/defaults")
        assert resp.status_code == 200
        data = resp.json()
        assert "tier_quotas" in data
        assert "paid_model_rules" in data
        assert "rotator" in data
        assert "model_defaults" in data
        assert data["tier_quotas"]["Free"]["hydrogen_models"]["daily_limit"] == 50
        assert (
            data["tier_quotas"]["Free"]["hydrogen_models"]["daily_token_limit"]
            == 10_000_000
        )

        bad_quota_resp = await client.put(
            "/config/yaml",
            json={
                "yaml_content": "tier_quotas:\n  Free:\n    flash_models:\n      daily_limit: -5\n"
            },
        )
        assert bad_quota_resp.status_code == 400


def test_rotator_scores_token_exhaustion_alongside_request_count(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from aistudio_api.application.account_rotator import AccountRotator, AccountStats
    from aistudio_api.infrastructure.account.account_store import (
        AccountMeta,
        AccountStore,
    )
    from aistudio_api.infrastructure.gateway.model_defaults import (
        invalidate_config_cache,
    )

    cfg = tmp_path / "quota_cfg.yaml"
    cfg.write_text(
        """
rotator:
  strategy: sticky
  stickiness_bonus: 400.0
  stickiness_threshold: 0.8
  drip_penalty: 500.0
  tier_weights:
    Free: 0.0
  cooldowns:
    rate_limited_short: 60
    rate_limited_drip: 300
    rate_limited_drip_extended: 600
tier_quotas:
  Free:
    hydrogen_models:
      match:
        contains: [hydrogen]
      daily_limit: 50
      daily_token_limit: 10000000
    default_limit: 20
"""
    )
    monkeypatch.setenv("AISTUDIO_CONFIG_FILE", str(cfg))
    invalidate_config_cache()

    store = MagicMock(spec=AccountStore)
    acc_busy_tok = AccountMeta(
        id="acc_1",
        name="BusyToken",
        email="busy@example.com",
        tier="Free",
        created_at="2026-01-01",
    )
    acc_fresh = AccountMeta(
        id="acc_2",
        name="Fresh",
        email="fresh@example.com",
        tier="Free",
        created_at="2026-01-01",
    )
    store.list_accounts.return_value = [acc_busy_tok, acc_fresh]

    rotator = AccountRotator(store)
    st1 = AccountStats(account_id="acc_1")
    # Only 5 requests, but 9M / 10M tokens (90% > stickiness_threshold 0.8)
    st1.record_success(
        model="gemini-4-hydrogen",
        usage={
            "prompt_tokens": 9_000_000,
            "completion_tokens": 0,
            "total_tokens": 9_000_000,
        },
    )
    st2 = AccountStats(account_id="acc_2")

    score1 = rotator._score_candidate(
        acc_busy_tok, st1, "gemini-4-hydrogen", current_account_id="acc_1"
    )
    score2 = rotator._score_candidate(
        acc_fresh, st2, "gemini-4-hydrogen", current_account_id="acc_1"
    )
    assert score2 < score1


@pytest.mark.asyncio
async def test_relay_info_removed():
    async with _client() as client:
        resp = await client.get("/auth/relay-info")
        assert resp.status_code == 404
        assert resp.headers["content-type"] == "application/json"
        assert resp.json() == {"detail": "Not Found"}


@pytest.fixture
def quota_file(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    monkeypatch.setattr(model_defaults, "_resolve_config_path", lambda _: path)
    yield path
    model_defaults.invalidate_config_cache()


@pytest.mark.asyncio
async def test_tier_quota_round_trip_and_resolution(quota_file):
    quota_file.write_text(
        "custom: keep\ntier_quotas:\n  overrides:\n"
        "    models/gemini-4-carbon: 5\n    gemini-4-neon: {daily_limit: 7}\n"
        "    gemini-3.1-pro-preview: 4\n    gemini-pro-image: 9\n    other: 6\n",
        encoding="utf-8",
    )
    async with _client() as client:
        url = "/rotation/tier-quotas"
        initial = (await client.get(url)).json()["editable_quotas"]
        assert set(initial["carbon"]) == {"ultra"}
        assert initial["neon"]["pro"]["daily_limit"] == 50
        assert model_defaults.resolve_tier_quota("Ultra", "gemini-4-carbon") == 5
        model_defaults.update_pool_capacity_settings({"resident_workers": 1})
        changes = {
            "carbon": {"ultra": {"daily_limit": 1, "daily_token_limit": 100_000}},
            "neon": {"pro": {"daily_limit": 75}, "ultra": {"daily_limit": 100_000}},
            "pro": {"pro": {"daily_token_limit": 1_000_000_000}, "ultra": {"daily_limit": 99}},
        }
        response = await client.put(url, json={"editable_quotas": changes})
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] and (await client.get(url)).json() == data
        assert data["tier_quotas"]["overrides"] == {"gemini-pro-image": 9, "other": 6}
        for pool, tiers in changes.items():
            for tier, patch in tiers.items():
                expected = {**initial[pool][tier], **patch}
                assert data["editable_quotas"][pool][tier] == expected
                for target in (("Ultra", "Ultra_20X") if tier == "ultra" else ("Pro",)):
                    assert model_defaults.resolve_tier_quota_limits(target, pool) == (
                        model_defaults.TierQuotaLimits(**expected)
                    )
        assert model_defaults.resolve_tier_quota("Ultra", "gemini-4-carbon") == 1
    saved = yaml.safe_load(quota_file.read_text(encoding="utf-8"))
    assert saved["tier_quotas"] == data["tier_quotas"]
    assert saved["custom"] == "keep" and saved["rotator"]["resident_workers"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "message"), [
    ({"tier_quotas": []}, "tier_quotas 必须是字典结构"),
    ({"carbon": {"pro": {"daily_limit": 5}}}, "无效的配额参数"),
    ({"pro": {"ultra": {"other": 1}}}, "无效的配额参数"),
    *[({"neon": {"pro": {"daily_limit": v}}}, "daily_limit 必须是正整数")
      for v in (True, 3.5, "2", 0, 100_001)],
    *[({"neon": {"pro": {"daily_limit": 55}, "ultra": {"daily_token_limit": v}}},
       "daily_token_limit 必须是正整数或 null")
      for v in (None, False, 99_999, 1_000_000_001)],
])
async def test_tier_quota_invalid_patch_is_atomic(quota_file, body, message):
    quota_file.write_bytes(b"custom: keep\n")
    async with _client() as client:
        response = await client.put("/rotation/tier-quotas", json=body)
        assert response.status_code == 400
        assert message in response.text
    assert quota_file.read_bytes() == b"custom: keep\n"


@pytest.fixture
def generation(monkeypatch):
    ctx = gemini.SessionContext(account_id="test", cookies={"SID": "dummy"})
    client = gemini.AIStudioClient()
    prepared = []

    async def prepare(**kwargs):
        request = gemini.PreparedRequest("https://upstream.test/rpc", {}, "[]", ctx=ctx)
        prepared.append(request)
        return request

    events = Mock()
    monkeypatch.setattr(client, "prepare_request", prepare)
    monkeypatch.setattr(gemini, "ensure_active_account", AsyncMock(return_value=ctx))
    monkeypatch.setattr(gemini, "acquire_account_generation_slot", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(gemini, "_record_request_rotator_event", events)
    monkeypatch.setattr(gemini, "_retry_limit", lambda: 2)
    monkeypatch.setattr(gemini, "_max_quota_switches", lambda: 0)
    monkeypatch.setattr(gemini, "try_switch_account", AsyncMock(return_value=False))
    monkeypatch.setattr(gemini.runtime_state, "account_service", None)
    monkeypatch.setattr(gemini.runtime_state, "rotator", None)
    monkeypatch.setattr(gemini.runtime_state, "record", Mock())
    req = gemini.GeminiGenerateContentRequest.model_validate(
        {"contents": [{"role": "user", "parts": [{"text": "test"}]}]}
    )
    return client, req, prepared, events


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize(("status", "expected"), [
    (503, ["error", "error"]), (429, ["rate_limited"]), (502, ["partial_usage"]),
    (403, ["error", "error"]),
])
async def test_rpc_accounting_across_retries(generation, monkeypatch, stream, status, expected):
    client, req, prepared, events = generation
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    def send(request):
        assert prepared[-1].rpc_dispatched and not prepared[-1].usage_accounted
        if status == 502:
            raise httpx.ReadError("disconnected")
        return httpx.Response(status, text="unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
        client.session._transport._client = http
        model = "models/gemini-4-neon"
        if stream:
            response = await gemini.handle_gemini_generate_content(model, req, client, stream=True)
            chunks = [chunk async for chunk in response.body_iterator]
            assert json.loads(chunks[-1].removeprefix("data: "))["error"]["code"] == status
        else:
            with pytest.raises(HTTPException) as caught:
                await gemini._do_generate_content(model, req, client)
            assert caught.value.status_code == status
    assert [call.args[0] for call in events.call_args_list] == expected
    assert len(prepared) == len(expected)
    assert len({id(p) for p in prepared}) == len(expected)
    assert all(p.usage_accounted and not p.has_meaningful_generation for p in prepared)
    if status == 502:
        assert events.call_args.kwargs["usage"]["total_tokens"] >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatched", [False, True])
async def test_stream_deadline_only_accounts_after_dispatch(generation, monkeypatch, dispatched):
    client, req, prepared, events = generation
    monkeypatch.setattr(gemini, "STREAM_GENERATION_TIMEOUT_SEC", 0)

    async def wait(*args):
        await asyncio.Event().wait()

    if not dispatched:
        monkeypatch.setattr(client.session._transport, "_acquire", wait)
    async with httpx.AsyncClient(transport=httpx.MockTransport(wait)) as http:
        client.session._transport._client = http
        response = await gemini.handle_gemini_generate_content(
            "models/gemini-4-neon", req, client, stream=True,
        )
        chunks = [chunk async for chunk in response.body_iterator]
        assert '"code": 504' in chunks[-1]
    assert prepared[0].rpc_dispatched is dispatched
    assert prepared[0].usage_accounted is dispatched
    if dispatched:
        events.assert_called_once()
        assert events.call_args.args == ("partial_usage",)
        assert events.call_args.kwargs["usage"]["total_tokens"] > 0
    else:
        events.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [GeneratorExit(), gemini.RequestError(503, "interrupted")])
async def test_interrupted_output_uses_observed_tokens_once(generation, failure):
    client, req, prepared, events = generation
    model = "models/gemini-4-neon"
    state = gemini._GenerationAttempt(model, est_input=8)
    normalized = gemini.normalize_gemini_request(req, model)
    with pytest.raises(type(failure)) as caught:
        async with state.open(0, client, gemini.Auth403RetryManager(), normalized=normalized) as rpc:
            rpc.rpc_dispatched = True
            state.observe("usage", {"prompt_tokens": 30, "completion_tokens": 11, "total_tokens": 41})
            state.observe("thinking", "abcd")
            assert state.has_meaningful_generation and rpc.has_meaningful_generation
            raise failure
    assert caught.value is failure
    assert state.usage_accounted and prepared[0].usage_accounted
    assert state.settle()["total_tokens"] == 41
    events.assert_called_once()
    assert events.call_args.args == ("partial_usage",)

