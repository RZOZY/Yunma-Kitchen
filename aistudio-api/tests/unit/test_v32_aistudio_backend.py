"""Offline V3.2 contract checks at the ASGI, persistence and IPC boundaries."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from aistudio_api.api import routes_accounts, routes_gemini, routes_openai, routes_system
from aistudio_api.api.dependencies import get_client
from aistudio_api.api.response_models import GeminiGenerateContentResponse
from aistudio_api.api.state import runtime_state
from aistudio_api.application import account_rotator as rotation
from aistudio_api.application import request_log
from aistudio_api.application.gemini_attempt import _GenerationAttempt
from aistudio_api.infrastructure.account.account_store import AccountMeta
from aistudio_api.infrastructure.gateway import egress_gate
from aistudio_api.infrastructure.gateway.session import SessionContext
from aistudio_api.infrastructure.waa import daemon

HELIUM = "gemini-helium"
NEON = "gemini-4-neon"
CARBON = "gemini-4-carbon"
MOCK_ENV = "AISTUDIO_DISABLE_WAA_SIGNER_FOR_MOCK_UPSTREAM"


def publish(path, **changes):
    state = {
        "decision": "allow", "blocked": False, "config_blocked": False,
        "last_verified_at": 100, "valid_until": 220, "published_at": 100,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps({**state, **changes}).encode())


@pytest.fixture
def gate(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(egress_gate, "time", SimpleNamespace(time=lambda: 200))
    return tmp_path / "mihomo" / "egress_gate.json"


@pytest.mark.parametrize("decision", ["allow", "grace"])
def test_gate_honors_verification_before_api_start_and_inclusive_bounds(gate, decision, monkeypatch):
    assert not hasattr(egress_gate, "_READER_STARTED_AT")
    publish(gate, decision=decision, published_at=198)
    for now in (100, 200, 220):
        monkeypatch.setattr(egress_gate.time, "time", lambda: now)
        assert not egress_gate.egress_blocked()
    monkeypatch.setattr(egress_gate.time, "time", lambda: 220.001)
    assert egress_gate.egress_blocked()


@pytest.mark.parametrize("changes", [
    {"decision": "block", "blocked": True}, {"decision": "block"}, {"decision": "unknown"},
    {"blocked": True}, {"blocked": 0}, {"config_blocked": True}, {"config_blocked": None},
    {"last_verified_at": 0}, {"last_verified_at": -1}, {"last_verified_at": 201},
    {"last_verified_at": True}, {"last_verified_at": "100"}, {"last_verified_at": float("nan")},
    {"valid_until": None}, {"valid_until": float("inf")}, {"valid_until": "220"},
    {"valid_until": 199, "published_at": 200}, {"decision": "grace", "valid_until": 199},
])
def test_gate_fails_closed(gate, changes):
    publish(gate, **changes)
    assert egress_gate.egress_blocked()


def test_gate_never_uses_shadow_copy_or_stale_cache(gate, tmp_path, monkeypatch):
    api_dir = tmp_path / "aistudio"
    monkeypatch.setenv("AISTUDIO_DATA_DIR", str(api_dir))
    monkeypatch.delenv("EGG_DATA_DIR")
    shadow = api_dir / "mihomo" / "egress_gate.json"
    publish(shadow)
    assert egress_gate.egress_blocked()
    publish(gate, blocked=True, decision="block")
    assert egress_gate.egress_blocked()
    publish(shadow, blocked=True, decision="block")
    publish(gate)
    assert not egress_gate.egress_blocked()
    for malformed in (b"{", b"null", b"[]", b'{"blocked":false,"updated_at":200}'):
        gate.write_bytes(malformed)
        assert egress_gate.egress_blocked()
    publish(gate)
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "explicit"))
    assert egress_gate.egress_blocked()
    authority = tmp_path / "explicit" / "mihomo" / "egress_gate.json"
    publish(authority)
    assert not egress_gate.egress_blocked()
    authority.unlink()
    assert egress_gate.egress_blocked()


def account_store(**tiers):
    accounts = {
        key: SimpleNamespace(id=key, name=key, email="", tier=tier, enabled=True)
        for key, tier in tiers.items()
    }
    return SimpleNamespace(
        list_accounts=lambda: list(accounts.values()),
        get_account=accounts.get,
        is_cookie_generation_current=lambda *_: True,
    )


@pytest.fixture
def rotator(monkeypatch, tmp_path):
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(rotation.settings, "persist_rotator", True)
    store = account_store(p="Pro")
    pool = rotation.AccountRotator(store)
    monkeypatch.setattr(runtime_state, "rotator", pool)
    monkeypatch.setattr(runtime_state, "account_service", store)
    return pool


@pytest.mark.asyncio
@pytest.mark.parametrize("checked_at", [1_700_000_000.125, None])
async def test_tier_checked_at_in_accounts_and_quota_matrix(rotator, monkeypatch, checked_at):
    account = AccountMeta(
        id="p", name="p", email="p@example.com", tier="Pro",
        created_at="2024-01-01T00:00:00Z", last_used=None, tier_checked_at=checked_at,
    )
    monkeypatch.setattr(runtime_state.account_service, "list_accounts", lambda: [account])
    assert routes_accounts.to_account_response(account).tier_checked_at == checked_at

    app = FastAPI()
    app.include_router(routes_accounts.router, prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/accounts")
    assert response.status_code == 200
    assert response.json()["accounts"][0]["tier_checked_at"] == checked_at
    assert rotator.get_quota_matrix()["accounts"][0]["tier_checked_at"] == checked_at


@pytest.mark.asyncio
async def test_both_protocols_settle_stream_and_json_leases_in_one_snapshot(rotator, monkeypatch):
    app = FastAPI()
    app.include_router(routes_gemini.router)
    app.include_router(routes_openai.router)
    app.include_router(routes_system.protected_router)
    app.dependency_overrides[get_client] = lambda: object()
    monkeypatch.setattr(routes_openai.moon_upstream, "match_upstream", lambda _: None)
    monkeypatch.setattr(routes_gemini.response_cache, "take", lambda _: None)
    monkeypatch.setattr(rotator, "_schedule_debounced_save", rotator.save_state)
    today = rotation.get_pacific_date_key()

    def attempt():
        return _GenerationAttempt(HELIUM, 5, ctx=SessionContext(account_id="p"), pt_date=today)

    async def generate(*args, **kwargs):
        state = attempt()
        await asyncio.sleep(0)
        state.observe("body", "ok")
        state.settle()
        state.settle()
        return GeminiGenerateContentResponse.model_validate({
            "candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
        })

    async def stream(*args, **kwargs):
        async def chunks():
            yield "data: {}\n\n"
            state = attempt()
            with request_log.bind_request_lease("unrelated-cleanup-context"):
                state.settle(partial=True, had_error=True)

        return StreamingResponse(chunks(), media_type="text/event-stream")

    monkeypatch.setattr(routes_openai, "_do_generate_content", generate)
    monkeypatch.setattr(routes_gemini, "handle_gemini_generate_content", stream)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        payload = {"model": HELIUM, "messages": [{"role": "user", "content": "hello"}]}
        responses = await asyncio.gather(
            client.post("/v1/chat/completions", headers={"X-Zy-Lease-Id": "z"}, json=payload),
            client.post(
                f"/v1beta/models/{HELIUM}:streamGenerateContent", headers={"x-zy-lease-id": "a"},
                json={"contents": [{"role": "user", "parts": [{"text": "hello"}]}]},
            ),
        )
        for response in responses:
            assert response.status_code == 200, response.text
        assert (await client.get("/rotation/matrix")).json()["settled_lease_ids"] == ["a", "z"]
        invalid = await client.post("/v1/chat/completions", headers={"X-Zy-Lease-Id": "unused"}, json=[])
        assert invalid.status_code == 400
        monkeypatch.setattr(routes_gemini.response_cache, "take", lambda _: {"text": "cached"})
        cached = await client.post("/v1/chat/completions", headers={"X-Zy-Lease-Id": "cache"}, json=payload)
        assert cached.status_code == 200
        assert rotator.settled_lease_ids == {"a", "z"}
        assert request_log.request_lease_id.get() == ""
    saved = json.loads(rotation.resolve_rotator_state_file().read_bytes())
    assert saved["__settled_leases__"] == {"pt_date": today, "ids": ["a", "z"]}
    restored = rotation.AccountRotator(rotator._store)
    assert restored.settled_lease_ids == {"a", "z"}
    assert restored.get_account_stats("p").get_model_daily(HELIUM).billable_used == 2
    restored.load_state()  # Exercise metadata exclusion before ghost cleanup can hide an error.
    assert set(restored._stats) == {"p"}


def test_skipped_writes_and_nonbillable_failures_never_settle(rotator, monkeypatch):
    with request_log.bind_request_lease("failed"):
        rotator.record_error("p", HELIUM)
    monkeypatch.setattr(rotation._account_store_mod, "is_primary_write_allowed", lambda: False)
    rotator.record_success("p", HELIUM, lease_id="success")
    rotator.record_partial_usage("p", HELIUM, lease_id="partial")
    matrix = rotator.get_quota_matrix()
    assert matrix["settled_lease_ids"] == []
    assert matrix["pool_totals"][HELIUM]["billable_used"] == 0


def test_full_day_ledger_rollover_and_stale_attempts(rotator, monkeypatch):
    day = "2026-12-31"
    monkeypatch.setattr(rotation, "get_pacific_date_key", lambda ts=None: day)
    monkeypatch.setattr(rotator, "_schedule_debounced_save", lambda: None)
    ids = [f"lease-{i}" for i in range(2051)]
    for key in ids:
        rotator.record_success("p", HELIUM, lease_id=key)
    rotator.record_partial_usage("p", HELIUM, lease_id=ids[0])
    rotator.record_success("p", HELIUM, lease_id="   ")
    rotator.record_partial_usage("p", HELIUM)
    rotator.record_partial_usage("unknown", HELIUM, lease_id="uncommitted")
    rotator.save_state()
    restored = rotation.AccountRotator(rotator._store)
    assert restored.get_quota_matrix()["settled_lease_ids"] == sorted(ids)
    assert restored.get_account_stats("p").get_model_daily(HELIUM).billable_used == len(ids) + 3
    old_day, day = day, "2027-01-01"
    assert rotation.AccountRotator(rotator._store).settled_lease_ids == set()
    for record in (restored.record_success, restored.record_partial_usage):
        record("p", HELIUM, attempt_pt_date=old_day, lease_id="late")
    matrix = restored.get_quota_matrix()
    assert matrix["pt_date"] == day
    assert matrix["settled_lease_ids"] == []
    assert matrix["pool_totals"][HELIUM]["billable_used"] == 0
    restored.save_state()
    saved = json.loads(rotation.resolve_rotator_state_file().read_bytes())
    assert saved["__settled_leases__"] == {"pt_date": day, "ids": []}
    assert saved["p"]["daily_models"] == {}
    restored.record_partial_usage("p", HELIUM, lease_id="new")
    restored.save_state()
    saved = json.loads(rotation.resolve_rotator_state_file().read_bytes())
    assert saved["__settled_leases__"] == {"pt_date": day, "ids": ["new"]}
    assert saved["p"]["daily_date_la"] == day
    assert saved["p"]["daily_models"][HELIUM]["partial_cancelled"] == 1


def test_lanes_are_a_union_of_usable_accounts_even_with_model_filter():
    store = account_store(
        p="Pro", u="Ultra_20X", f="Free", restricted="Ultra", stale="Pro", disabled="Free",
        expired="Free", exhausted="Ultra", empty="Free", cooling="Pro",
    )
    store.get_account("disabled").enabled = False
    pool = rotation.AccountRotator(store)
    stats = pool.get_account_stats
    stats("restricted").restricted_until = rotation.time.time() + 600
    stats("stale").auth_errors = 1
    stats("expired").session_expired = True
    stats("empty").get_model_daily(HELIUM).total_tokens = 10**10
    for model in (NEON, HELIUM):
        stats("exhausted").get_model_daily(model).success = 10**6
        stats("cooling").get_model_daily(model).cooldown_until = rotation.time.time() + 600
    matrix = pool.get_quota_matrix()
    assert matrix["shared_paid_non4c_lanes"] == 5
    assert matrix["free_helium_lanes"] == 3
    assert matrix["pool_totals"][NEON]["available_lanes"] == 5
    assert matrix["pool_totals"][HELIUM]["available_lanes"] == 8
    stats("p").get_model_daily(HELIUM).success = 10**6
    stats("u").get_model_daily(NEON).total_tokens = 10**10
    filtered = pool.get_quota_matrix([CARBON])
    assert filtered["models"] == [CARBON]
    assert filtered["shared_paid_non4c_lanes"] == 5
    assert filtered["free_helium_lanes"] == 3
    stats("u").get_model_daily(HELIUM).success = 10**6
    assert pool.get_quota_matrix()["shared_paid_non4c_lanes"] == 3
    pool.region_emergency_stop = True
    stopped = pool.get_quota_matrix()
    assert stopped["shared_paid_non4c_lanes"] == stopped["free_helium_lanes"] == 0


@pytest.fixture
def signer(monkeypatch, tmp_path):
    binary = tmp_path / "signer"
    binary.write_bytes(b"offline")
    binary.chmod(0o700)
    monkeypatch.setenv("AISTUDIO_WAA_SIGNER_BIN", str(binary))
    monkeypatch.delenv(MOCK_ENV, raising=False)
    monkeypatch.setattr(daemon, "_signer_process", None)
    monkeypatch.setattr(daemon, "get_signer_process", Mock(side_effect=AssertionError("created pool")))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError("spawned")))
    return binary


@pytest.mark.asyncio
async def test_signer_mock_missing_and_down(signer, monkeypatch):
    assert (await daemon.probe_waa_signer())["status"] == "daemon_down"
    signer.unlink()
    assert (await daemon.probe_waa_signer())["status"] == "binary_missing"
    monkeypatch.setenv(MOCK_ENV, "yes")
    assert (await daemon.probe_waa_signer())["status"] == "mock_disabled"


@pytest.mark.asyncio
async def test_signer_correlated_health_on_both_gets_and_bounded_failure(signer, monkeypatch):
    app = FastAPI()
    app.include_router(routes_system.public_router)
    app.include_router(routes_system.protected_router)
    monkeypatch.setattr(runtime_state, "model_stats", {})
    pool = daemon.SignerProcessPool(1, 2, 1)
    monkeypatch.setattr(daemon, "_signer_process", pool)
    process = pool._shared
    process._ensure_loop_primitives()
    process.ensure_started = AsyncMock(side_effect=AssertionError("tried to start"))
    process.stop = AsyncMock(side_effect=AssertionError("tried to stop"))
    reader = asyncio.StreamReader()
    reply_ok = True

    def write(data):
        request = json.loads(data)
        assert request["method"] == "health"
        reader.feed_data(json.dumps({"id": request["id"], "ok": reply_ok}).encode() + b"\n")

    pipe = SimpleNamespace(write=write, drain=AsyncMock())
    process._proc = SimpleNamespace(stdin=pipe, stdout=reader, returncode=None)
    read_task = asyncio.create_task(process._read_stdout_loop())
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for path in ("/stats", "/health"):
                response = await client.get(path)
                assert response.status_code == 200
                diagnostic = response.json()["waa_signer"]
                assert diagnostic["status"] == "ipc_healthy"
                assert diagnostic["detail"]
        reply_ok = False
        assert (await daemon.probe_waa_signer())["status"] == "daemon_down"
        pipe.write = Mock()
        assert (await daemon.probe_waa_signer(timeout=0.1))["status"] == "daemon_down"
        async with process._write_lock:
            assert (await daemon.probe_waa_signer(timeout=0.1))["status"] == "daemon_down"
        pipe.write.assert_called_once()
        pipe.write = Mock(side_effect=BrokenPipeError)
        assert (await daemon.probe_waa_signer())["status"] == "daemon_down"
        assert not process._pending
        process.ensure_started.assert_not_awaited()
        process.stop.assert_not_awaited()
    finally:
        reader.feed_eof()
        await read_task
