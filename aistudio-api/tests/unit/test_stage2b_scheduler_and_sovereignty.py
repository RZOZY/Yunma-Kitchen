"""Stage 2B scheduling and authority, with a real store and offline upstream boundaries."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from aistudio_api.api.app import app
from aistudio_api.api.state import runtime_state
from aistudio_api.application import (
    account_orchestrator as orchestration,
    account_rotator as rotation,
    api_service_gemini as gemini,
)
from aistudio_api.application.account_service import AccountService
from aistudio_api.config import settings
from aistudio_api.domain.errors import (
    AccountVerificationRequiredError,
    AuthError,
    ModelLockedError,
    RequestError,
    SessionExpiredError,
    UsageLimitExceeded,
    classify_error,
)
from aistudio_api.infrastructure.account import account_store, cookie_parser
from aistudio_api.infrastructure.gateway import model_defaults
from aistudio_api.infrastructure.gateway.model_discovery import model_discovery
from aistudio_api.infrastructure.gateway.session import GatewaySession

MODEL = "gemini-3.8-flash"


@pytest.fixture
async def pool(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "persist_rotator", False)
    monkeypatch.setattr(settings, "api_keys", frozenset())
    monkeypatch.setattr(orchestration, "_last_switch_time", 0.0)
    store = account_store.AccountStore(tmp_path / "accounts")
    service = AccountService(store)
    first, second = [
        store.save_account(
            name=name,
            email=f"{name}@example.test",
            cookie_id=f"gen-{name}",
            tier=tier,
            storage_state={"cookies": [{"name": "SID", "value": name}]},
        )
        for name, tier in (("first", "Free"), ("second", "Pro"))
    ]
    session = GatewaySession()
    await service.activate_account(first.id, session)
    rotator = rotation.AccountRotator(store)
    client = SimpleNamespace(session=session)
    monkeypatch.setattr(runtime_state, "account_service", service)
    monkeypatch.setattr(runtime_state, "rotator", rotator)
    monkeypatch.setattr(runtime_state, "client", client)
    monkeypatch.setattr(runtime_state, "record", Mock())
    return SimpleNamespace(
        first=first,
        second=second,
        store=store,
        service=service,
        rotator=rotator,
        ctx=session.active_context,
        client=client,
        stats=rotator.get_account_stats(first.id),
    )


async def fail(pool, error, attempt=0):
    return await gemini.handle_attempt_exception(
        error,
        attempt=attempt,
        model_path=MODEL,
        normalized_model=MODEL,
        request_ctx=pool.ctx,
    )


@pytest.mark.parametrize(
    "marker", ["unsupportedRegion", "unsupported region", "available-regions"]
)
async def test_region_freezes_dispatch_and_both_apis(pool, marker, monkeypatch):
    switch = AsyncMock()
    monkeypatch.setattr(gemini, "try_switch_account", switch)
    error = classify_error(403, json.dumps({"reason": marker}))
    with pytest.raises(HTTPException) as caught:
        await fail(pool, error)
    assert caught.value.status_code == 403
    switch.assert_not_called()
    rotator = pool.rotator
    assert rotator.region_emergency_stop and rotator.region_emergency_at > 0
    assert rotator.region_emergency_reason
    assert not rotator.is_account_available(pool.second.id)
    assert await rotator.get_next_account(MODEL) is None
    with pytest.raises(HTTPException) as stopped:
        await orchestration.ensure_active_account(0, MODEL)
    assert stopped.value.status_code == 503
    assert not pool.stats.session_expired and pool.stats.restricted_until == 0
    rotator.clear_all_cooldowns()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        for path in ("/api/rotation", "/api/accounts"):
            response = await api.get(path)
            assert response.status_code == 200
            payload = response.json()
            for key, value in rotator.region_status().items():
                assert payload[key] == rotator.get_all_stats()[key] == value
            rows = payload["accounts"]
            if isinstance(rows, dict):
                rows = rows.values()
            assert {row["health_state"] for row in rows} == {"region_blocked"}
        reset = await api.post(
            "/api/rotation/clear-cooldown", json={"clear_emergency_stop": True}
        )
        assert reset.status_code == 200
    assert not rotator.region_emergency_stop and rotator.region_emergency_at == 0
    assert rotator.is_account_available(pool.second.id)


async def test_verification_suspends_only_the_failed_generation(pool):
    error = classify_error(403, '{"reason":"verificationRequired"}')
    assert isinstance(error, AccountVerificationRequiredError)
    manager = gemini.Auth403RetryManager()
    assert await manager.handle_403(
        error, model=MODEL, client=pool.client, request_ctx=pool.ctx
    )
    assert not manager.count and not manager.force_recreate_signer
    assert pool.service.get_active_account().id == pool.second.id
    assert pool.service.get_account(pool.first.id).enabled
    assert pool.stats.verification_required and pool.stats.verification_required_at > 0
    assert not pool.stats.is_available() and not pool.stats.session_expired
    assert pool.stats.restricted_until == 0
    rows = pool.rotator.get_all_stats()
    assert rows[pool.first.id]["health_state"] == "verification_required"
    assert rows[pool.second.id]["health_state"] == "healthy"


async def test_authentication_forces_one_new_signature_then_switches(pool):
    manager = gemini.Auth403RetryManager(max_retries=5)
    manager.current_prepared = SimpleNamespace(ctx=pool.ctx)
    error = AuthError("authentication")
    assert await manager.handle_403(error, model=MODEL, client=pool.client)
    assert manager.force_recreate_signer and manager.current_prepared is None
    assert manager.pinned_ctx is pool.ctx and not pool.stats.session_expired
    assert await manager.handle_403(
        error, model=MODEL, client=pool.client, request_ctx=pool.ctx
    )
    assert manager.count == 1 and not manager.force_recreate_signer
    assert pool.stats.session_expired and pool.stats.restricted_until == 0
    assert pool.service.get_active_account().id == pool.second.id


async def test_cookie_rebuild_is_bounded(pool, monkeypatch):
    rotate = AsyncMock(
        return_value={
            "ok": True,
            "cookies": {"__Secure-1PSIDTS": "fresh"},
            "updated": ["__Secure-1PSIDTS"],
        }
    )
    verify = AsyncMock(return_value=(True, 200, "ok"))
    monkeypatch.setattr(pool.service, "rotate_account_cookies", rotate)
    monkeypatch.setattr(cookie_parser, "verify_makersuite_auth", verify)
    assert await fail(pool, SessionExpiredError("authentication"))
    assert not pool.stats.session_expired
    assert await fail(pool, SessionExpiredError("authentication"), attempt=1)
    rotate.assert_awaited_once()
    verify.assert_awaited_once()
    assert (
        pool.stats.session_expired
        and pool.service.get_active_account().id == pool.second.id
    )


@pytest.mark.parametrize(
    "error",
    [
        UsageLimitExceeded("RPM"),
        classify_error(429, "too many requests"),
        RequestError(503, "overloaded"),
    ],
)
async def test_transient_switch_no_delay_or_cooldown(pool, error, monkeypatch):
    monkeypatch.setattr(
        orchestration,
        "get_pool_capacity_settings",
        lambda: {"min_switch_interval_sec": 99, "per_account_concurrency": 4},
    )
    monkeypatch.setattr(orchestration, "_last_switch_time", rotation.time.time())
    sleep = AsyncMock()
    monkeypatch.setattr(orchestration.asyncio, "sleep", sleep)
    assert await fail(pool, error)
    sleep.assert_not_awaited()
    assert pool.service.get_active_account().id == pool.second.id
    assert pool.stats.get_model_daily(MODEL).cooldown_until >= 0.0
    if isinstance(error, UsageLimitExceeded) or "too many" in str(error).lower():
        assert not pool.stats.is_available(MODEL)
    else:
        assert pool.stats.is_available(MODEL)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026-03-08T08:00:00Z", "2026-03-09T07:00:00Z"),
        ("2026-11-01T07:00:00Z", "2026-11-02T08:00:00Z"),
    ],
)
def test_daily_reset_uses_pacific_calendar(monkeypatch, start, end):
    now = datetime.fromisoformat(start).timestamp()
    monkeypatch.setattr(rotation.time, "time", lambda: now)
    stats = rotation.AccountStats("a")
    stats.record_rate_limited(MODEL, message="RPD exhausted")
    assert (
        stats.get_model_daily(MODEL).cooldown_until
        == datetime.fromisoformat(end).timestamp()
    )
    assert not stats.is_available(MODEL) and stats.is_available("unrelated")


@pytest.mark.parametrize("as_epoch", [True, False])
async def test_absolute_deadline_precedes_relative_hint_and_survives_date_change(
    pool, as_epoch
):
    deadline = int(rotation.time.time()) + 100000
    iso = datetime.fromtimestamp(deadline, UTC).isoformat()
    error = classify_error(
        429,
        json.dumps(
            {
                "message": "daily limit resets in 1 hour",
                "padding": "x" * 250,
                "details": [{"resetsAt": deadline if as_epoch else iso}],
            }
        ),
    )
    assert await fail(pool, error)
    pool.stats.daily_date_la = "2020-01-01"
    row = pool.rotator.get_all_stats()[pool.first.id]
    assert row["health_state"] == "cooldown"
    cooldown = row["model_cooldowns"][MODEL]
    assert cooldown["cooldown_until"] == deadline and cooldown["resets_at"] == iso
    assert (
        cooldown["drip_mode"]
        and cooldown["cooldown_remaining"] == row["cooldown_remaining"]
    )
    assert pool.rotator.is_account_available(pool.second.id, MODEL)
    assert pool.stats.is_available("unrelated")
    pool.stats.record_rate_limited("unrelated", message="resets in 2 hours, 5 minutes")
    assert pool.stats.get_cooldown_remaining("unrelated") == pytest.approx(7500, abs=1)


@pytest.mark.parametrize("tier", ["Free", "Trial"])
async def test_paid_only_filter_and_locked_model_switch(pool, tier, monkeypatch):
    pool.first.tier = pool.ctx.tier = tier
    monkeypatch.setattr(
        model_discovery, "get_required_tiers", lambda _: ["Pro", "Ultra"]
    )
    assert not pool.rotator.is_account_available(pool.first.id, MODEL)
    pool.second.enabled = False
    assert await pool.rotator.get_next_account(MODEL) is None
    pool.second.enabled = True
    assert (await pool.rotator.get_next_account(MODEL)).id == pool.second.id
    manager = gemini.Auth403RetryManager()
    assert await manager.handle_403(
        ModelLockedError("locked"),
        model=MODEL,
        client=pool.client,
        request_ctx=pool.ctx,
    )
    assert manager.pinned_ctx.tier == "Pro"
    assert not manager.count and not manager.force_recreate_signer
    assert pool.stats.is_available(MODEL) and pool.stats.restricted_until == 0


async def test_only_explicit_unlock_clears_flags(pool):
    rotator, aid = pool.rotator, pool.first.id
    rotator.record_session_expired(aid)
    rotator.record_verification_required(aid, "verify")
    rotator.record_restricted(aid)
    rotator.record_rate_limited(aid, MODEL, message="daily")
    rotator.trigger_region_emergency_stop("unsupportedRegion")
    pool.stats.clear_cooldown(MODEL)
    rotator.clear_cooldown(aid)
    rotator.clear_all_cooldowns()
    assert pool.stats.session_expired and pool.stats.verification_required
    assert (
        pool.stats.restricted_until
        == pool.stats.get_model_daily(MODEL).cooldown_until
        == 0
    )
    assert rotator.region_emergency_stop
    rotator.clear_cooldown(aid, clear_emergency_stop=True)
    assert not rotator.region_emergency_stop and not pool.stats.is_available()
    rotator.clear_cooldown(aid, clear_auth_flags=True)
    assert pool.stats.is_available() and not pool.stats.verification_reason


async def test_cursor_and_dispatch_do_not_write_registry(pool, tmp_path, monkeypatch):
    state = tmp_path / "rotation.json"
    monkeypatch.setattr(settings, "persist_rotator", True)
    monkeypatch.setattr(rotation, "resolve_rotator_state_file", lambda: state)
    monkeypatch.setattr(
        model_defaults,
        "get_configured_rotator_settings",
        lambda: {"strategy": "round_robin", "protect_ultra_tier": False},
    )
    write = Mock(wraps=account_store._atomic_write_json)
    monkeypatch.setattr(account_store, "_atomic_write_json", write)
    rotator = pool.rotator
    first = await rotator.get_next_account(MODEL)
    second = await rotator.get_next_account(MODEL)
    assert first.id != second.id
    rotator.advance_model_cursor(MODEL, first.id)
    assert rotator.get_model_cursor(MODEL) == second.id
    assert not state.exists()
    for _ in range(2):
        await orchestration.ensure_active_account(0, MODEL)
    rotator.record_success(first.id, MODEL)
    write.assert_not_called()
    assert "__model_cursor__" not in json.loads(state.read_bytes())
    assert rotation.AccountRotator(pool.store).get_all_model_cursors() == {}


@pytest.mark.parametrize("variable", ["EGG_PEER_ROLE", "PEER_ROLE", "GATEWAY_PEER_ROLE"])
@pytest.mark.parametrize("role", ["standby", "secondary"])
def test_standalone_persists_account_and_billable_usage(tmp_path, monkeypatch, variable, role):
    for name in ("EGG_PEER_ROLE", "PEER_ROLE", "GATEWAY_PEER_ROLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, role)
    assert account_store.is_primary_write_allowed() is True
    monkeypatch.setattr(settings, "persist_rotator", True)
    monkeypatch.setattr(rotation, "resolve_rotator_state_file", lambda: tmp_path / "rotation.json")
    directory = tmp_path / "accounts"
    store = account_store.AccountStore(directory)
    account = store.save_account(name="local", email=None, storage_state={"cookies": []})
    store.update_account(account.id, "renamed")
    rotator = rotation.AccountRotator(store)
    model = "gemini-helium"
    rotator.record_success(account.id, model, usage={"prompt_tokens": 100, "completion_tokens": 23})
    rotator.save_state()

    registry = json.loads((directory / "registry.json").read_bytes())
    assert registry["accounts"][account.id]["name"] == "renamed"
    assert json.loads((directory / account.id / "meta.json").read_bytes())["name"] == "renamed"
    assert store.reload_from_disk()["account_count"] == 1
    assert store.get_account(account.id).name == "renamed"
    restored = rotation.AccountRotator(store)
    daily = restored.get_account_stats(account.id).get_model_daily(model)
    assert (daily.requests, daily.success, daily.billable_used, daily.total_tokens) == (1, 1, 1, 123)
    totals = restored.get_quota_matrix([model])["pool_totals"][model]
    assert (totals["remaining"], totals["tokens_remaining"]) == (49, 10_000_000 - 123)


async def test_standalone_allows_http_mutations_and_preserves_relay_shape(pool, monkeypatch):
    monkeypatch.setenv("EGG_PEER_ROLE", "standby")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        updated = await api.put(f"/api/accounts/{pool.first.id}/group", json={"group": "local"})
        assert updated.status_code == 200
        assert pool.store.get_account(pool.first.id).group == "local"
        relay = await api.get(
            "/api/accounts", headers={"X-Relay-Source": "yunma-kitchen"}
        )
        assert relay.json() == (await api.get("/accounts")).json()
        assert {a["id"] for a in relay.json()} == {pool.first.id, pool.second.id}


async def test_health_and_region_persist_without_restoring_legacy_cursor(
    pool, tmp_path, monkeypatch
):
    path = tmp_path / "rotator.json"
    monkeypatch.setattr(settings, "persist_rotator", True)
    monkeypatch.setattr(rotation, "resolve_rotator_state_file", lambda: path)
    pool.rotator.record_verification_required(pool.first.id, "verificationRequired")
    pool.rotator.trigger_region_emergency_stop("unsupportedRegion")
    data = json.loads(path.read_bytes())
    data["__model_cursor__"] = {MODEL: pool.second.id}
    path.write_bytes(json.dumps(data).encode())
    restored = rotation.AccountRotator(pool.store)
    assert restored.get_model_cursor(MODEL) is None
    assert restored.region_status() == pool.rotator.region_status()
    restored.clear_all_cooldowns(clear_emergency_stop=True)
    assert (
        restored.get_all_stats()[pool.first.id]["health_state"]
        == "verification_required"
    )
    assert "__model_cursor__" not in json.loads(path.read_bytes())


async def test_no_alternative_transient_failure_does_not_retry_same_account(
    pool, monkeypatch
):
    pool.second.enabled = False
    activate = AsyncMock()
    monkeypatch.setattr(pool.service, "activate_account", activate)
    with pytest.raises(HTTPException) as error:
        await fail(pool, UsageLimitExceeded("RPM"))
    assert error.value.status_code == 429
    activate.assert_not_called()
    assert 14 <= pool.stats.get_cooldown_remaining(MODEL) <= 26
    assert not pool.stats.is_available(MODEL)


async def test_new_suspension_invalidates_queued_signer_rebuild(pool):
    manager = gemini.Auth403RetryManager()
    assert await manager.handle_403(
        AuthError("authentication"),
        model=MODEL,
        client=pool.client,
        request_ctx=pool.ctx,
    )
    assert manager.retry_context(MODEL) is pool.ctx
    pool.rotator.record_verification_required(pool.first.id, "verificationRequired")
    assert manager.retry_context(MODEL) is None


async def test_authentication_reason_without_live_client_preserves_failure(
    pool, monkeypatch
):
    monkeypatch.setattr(runtime_state, "client", None)
    failure = classify_error(400, '{"reason":"authentication"}')
    assert isinstance(failure, SessionExpiredError)
    with pytest.raises(HTTPException) as caught:
        await fail(pool, failure, attempt=1)
    assert caught.value.status_code == 401
    assert pool.stats.session_expired
    assert pool.rotator.is_account_available(pool.second.id)


async def test_account_and_rotation_cooldown_views_match(pool):
    pool.rotator.record_rate_limited(pool.first.id, MODEL, message="daily")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        accounts = (await api.get("/api/accounts")).json()["accounts"]
        rows = (await api.get("/api/rotation")).json()["accounts"]
    first = next(row for row in accounts if row["id"] == pool.first.id)
    second = next(row for row in accounts if row["id"] == pool.second.id)
    assert first["health_state"] == "cooldown"
    assert second["health_state"] == "healthy"
    assert not second["model_cooldowns"]
    for row in (first, rows[pool.first.id]):
        assert row["cooldown_remaining"] > 0
        assert (
            row["model_cooldowns"][MODEL]["cooldown_until"]
            == pool.stats.get_model_daily(MODEL).cooldown_until
        )
