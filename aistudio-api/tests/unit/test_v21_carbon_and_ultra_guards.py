from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from aistudio_api.application import account_orchestrator as pool
from aistudio_api.application import api_service_gemini as api
from aistudio_api.application import chat_service as chat
from aistudio_api.api.schemas import GeminiGenerateContentRequest
from aistudio_api.infrastructure.gateway.wire_types import ThinkingLevel as Level


@pytest.mark.asyncio
async def test_ultra_queue(monkeypatch):
    monkeypatch.delenv("AISTUDIO_ULTRA_PER_ACCOUNT_CONCURRENCY", raising=False)
    monkeypatch.delenv("AISTUDIO_PER_ACCOUNT_CONCURRENCY", raising=False)
    monkeypatch.setattr(pool, "PER_ACCOUNT_CONCURRENCY", 4)
    monkeypatch.setattr(pool, "check_region_emergency", lambda: None)
    monkeypatch.setattr(pool, "get_pool_capacity_settings", lambda: {
        "ultra_queue_timeout_sec": 0, "per_account_concurrency": 4, "queue_timeout_sec": 45,
    })
    service = SimpleNamespace(get_account=lambda aid: SimpleNamespace(tier=aid))
    monkeypatch.setattr(pool, "runtime_state", SimpleNamespace(account_service=service, rotator=None))
    assert pool.account_concurrency_limit("ultra") == 1
    assert pool.account_concurrency_limit("pro") == 4
    async with pool.acquire_account_generation_slot("ultra", model="gemini-4-carbon"):
        with pytest.raises(HTTPException) as caught:
            async with pool.acquire_account_generation_slot("ultra", model="gemini-4-carbon"):
                pytest.fail("second lease")
        assert caught.value.status_code == 429
        assert "当前唯一 4C Ultra 灶台" in caught.value.detail["message"]
        assert caught.value.detail["type"] == "rate_limit_exceeded"


@pytest.mark.asyncio
async def test_single_ultra_503(monkeypatch):
    rotator = Mock()
    rotator.is_account_available.return_value = True
    monkeypatch.setattr(api, "runtime_state", SimpleNamespace(rotator=rotator, account_service=None))
    monkeypatch.setattr(api, "_retry_limit", lambda: 3)
    monkeypatch.setattr(api, "_request_account", lambda ctx: (None, "ultra"))
    monkeypatch.setattr(api, "try_switch_account", AsyncMock(return_value=False))
    sleep = AsyncMock()
    monkeypatch.setattr(api.asyncio, "sleep", sleep)
    model = "gemini-4-carbon"

    async def attempt(n, yielded=False):
        return await api.handle_attempt_exception(
            api.RequestError(503, "busy"), attempt=n, model_path=model,
            normalized_model=model, has_yielded_data=yielded,
        )

    assert await attempt(0)
    rotator.is_account_available.assert_called_once_with("ultra", model=model)
    assert 1.5 <= sleep.await_args.args[0] <= 2
    for n, yielded in [(0, True), (1, False)]:
        with pytest.raises(HTTPException) as caught:
            await attempt(n, yielded)
        assert caught.value.status_code == 503
    assert sleep.await_count == 1
    assert api.try_switch_account.await_count == 2


@pytest.mark.asyncio
async def test_generation_deadline(monkeypatch):
    import asyncio

    monkeypatch.setattr(api, "GENERATION_TIMEOUT_SEC", 0)
    monkeypatch.setattr(api, "_generate_with_retries", lambda *args, **kwargs: asyncio.sleep(1))
    with pytest.raises(HTTPException) as caught:
        await api._do_generate_content("models/gemini-4-carbon", None, None)
    assert caught.value.status_code == 504


@pytest.mark.parametrize("name,size,level,budget,expected,cap", [
    ("carbon", 80000, Level.HIGH, None, Level.MEDIUM, None),
    ("carbon", 80001, Level.HIGH, None, Level.MEDIUM, None),
    ("carbon", 80001, Level.XHIGH, 12289, Level.MEDIUM, 8192),
    ("carbon", 80001, None, 16000, Level.MEDIUM, 8192),
    ("carbon", 80001, Level.LOW, None, Level.LOW, None),
    ("carbon", 80001, None, 0, None, 0),
    ("neon", 80001, Level.HIGH, 16000, Level.MEDIUM, 8192),
])
def test_thinking(name, size, level, budget, expected, cap):
    req = GeminiGenerateContentRequest.model_validate({
        "contents": [{"parts": [{"text": "中" * size}]}],
        "generationConfig": {"thinkingConfig": chat.AistudioThinkingConfig(level=level, budget=budget).to_wire()},
    })
    overrides = chat.normalize_gemini_request(req, "pg-gemini-4-" + name).generation_config_overrides
    assert overrides["thinking_config"] == chat.AistudioThinkingConfig(level=expected, budget=cap).to_wire()


@pytest.mark.asyncio
@pytest.mark.parametrize("active,state,status", [
    ("pro", "missing", 403),
    ("pro", "quota", 429),
    ("pro", "cooling", 429),
    ("ultra", "cooling", 429),
    ("pro", "disabled", 503),
    ("pro", "expired", 503),
    ("pro", "verification", 503),
    ("pro", "restricted", 503),
    ("ultra", "elapsed", 503),
])
async def test_carbon_cooldown_dispatch(monkeypatch, active, state, status):
    from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

    model = "models/gemini-4-carbon"
    now = 1735689600
    monkeypatch.setattr(pool, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(model_discovery, "get_required_tiers", lambda m: ("Ultra",))
    monkeypatch.setattr(model_discovery, "get_required_tier", lambda m: "Ultra")
    monkeypatch.setattr(pool, "_rotator_strategy", lambda: "sticky")
    monkeypatch.setattr(pool, "_try_switch_account_with_context", AsyncMock(return_value=(False, None)))
    accounts = {
        "pro": SimpleNamespace(id="pro", tier="Pro"),
        "ultra": SimpleNamespace(id="ultra", tier="Ultra", enabled=state != "disabled"),
    }
    if state == "missing":
        del accounts["ultra"]
    service = SimpleNamespace(get_active_account=lambda: accounts[active], list_accounts=accounts.values)
    stats = SimpleNamespace(
        session_expired=state == "expired",
        verification_required=state == "verification",
        restricted_until=now + 60 if state == "restricted" else 0,
        _quota_siblings=lambda m: (m, m.removeprefix("models/")),
        quota_exhausted=state == "quota",
        daily_models={} if state == "quota" else {"gemini-4-carbon": SimpleNamespace(
            cooldown_until=now if state == "elapsed" else now + 119.5
        )},
    )
    rotator = SimpleNamespace(
        is_account_available=lambda *args, **kwargs: False,
        get_account_stats=lambda aid: stats,
    )
    monkeypatch.setattr(pool, "runtime_state", SimpleNamespace(account_service=service, rotator=rotator))
    with pytest.raises(HTTPException) as caught:
        await pool.ensure_active_account(0, model)
    error = caught.value
    assert error.status_code == status
    if status == 429:
        assert error.headers["Retry-After"] == ("57600" if state == "quota" else "120")
        assert error.detail["type"] == "rate_limit_exceeded"
        assert error.detail["message"] == (
            "所有 Ultra 账号均处于冷却或配额用尽中，请于次日 00:00 BJT 重试（本次不扣饭票）。"
        )
    elif status == 403:
        assert error.detail["type"] == "permission_denied"
    else:
        assert error.detail
