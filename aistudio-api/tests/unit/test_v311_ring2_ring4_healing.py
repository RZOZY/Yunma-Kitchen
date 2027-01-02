"""Offline coverage for request-scoped model-lock recovery and launch admission."""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from aistudio_api.api import routes_gemini, routes_openai
from aistudio_api.api.dependencies import get_client
from aistudio_api.api.schemas import GeminiGenerateContentRequest
from aistudio_api.api.state import runtime_state
from aistudio_api.application import (
    account_orchestrator,
    account_rotator,
    api_service_gemini as gemini,
    model_lock_healing,
    request_log,
)
from aistudio_api.application.account_service import AccountService
from aistudio_api.application.rotator_models import AttemptReservation, CARBON
from aistudio_api.application.tier_reconcile import TierProbe
from aistudio_api.infrastructure.account import cookie_parser
from aistudio_api.infrastructure.account.account_store import AccountStore
from aistudio_api.infrastructure.gateway.client import PreparedRequest
from aistudio_api.infrastructure.gateway.session import SessionContext
from aistudio_api.infrastructure.gateway.wire_types import GenerationTrace

NEON = "gemini-4-neon"
HELIUM = "gemini-helium"
HEADER = "X-AiStudio-Pool-State-Version"
BODY = {"contents": [{"role": "user", "parts": [{"text": "hello"}]}]}


def evidence(tier):
    return cookie_parser.BenefitProbeResult(True, 200, "ok", tier)


class Client:
    def __init__(self):
        self.calls = []
        self.errors = []
        self.before_error = []

    async def prepare_request(self, *, model, ctx, **kwargs):
        return PreparedRequest("offline", {}, "", model=model, ctx=ctx)

    def dispatch(self, model, prepared):
        prepared.rpc_dispatched = True
        self.calls.append((prepared.ctx.account_id, model))
        if self.errors:
            raise self.errors.pop(0)

    async def generate_content(self, *, model, prepared):
        self.dispatch(model, prepared)
        return SimpleNamespace(
            text="ok", thinking="", usage={}, candidates=[], images=[],
            reasoning_images=[], function_calls=[], function_responses=[], response_id="",
        )

    async def stream_generate_content(self, *, model, prepared):
        prepared.rpc_dispatched = True
        if self.errors:
            for event in self.before_error:
                yield event
        self.dispatch(model, prepared)
        yield "body", "ok"


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setattr(account_rotator.settings, "persist_rotator", False)
    monkeypatch.setenv("AISTUDIO_MIN_LAUNCH_INTERVAL_SEC", "0")
    store = AccountStore(tmp_path / "accounts")
    for aid in ("a", "b", "c"):
        store.save_account(
            name=aid, email=None, account_id=aid, tier="Ultra", cookie_id=f"gen-{aid}",
            storage_state={"cookies": [{"name": "SAPISID", "value": aid}]},
        )
    rotator = account_rotator.AccountRotator(store)
    client = Client()
    monkeypatch.setattr(runtime_state, "rotator", rotator)
    monkeypatch.setattr(runtime_state, "account_service", AccountService(store))
    monkeypatch.setattr(runtime_state, "client", client)
    monkeypatch.setattr(runtime_state, "record", Mock())
    monkeypatch.setattr(gemini, "_retry_limit", lambda: 3)
    probe = AsyncMock(return_value=evidence(None))
    monkeypatch.setattr(cookie_parser, "probe_account_benefit_strict", probe)

    def context(aid):
        account = store.get_account(aid)
        return SessionContext(
            account_id=aid, cookie_id=account.cookie_id, tier=account.tier,
            auth_user=account.auth_user, cookies={"SAPISID": aid},
        )

    async def bind(lease):
        return context(lease.account_id)

    monkeypatch.setattr(gemini, "bind_reserved_account", bind)
    reservations = []
    reserve = rotator.reserve_attempt

    async def track(model, *args, **kwargs):
        excluded = set(kwargs["excluded_ids"])
        lease = await reserve(model, *args, **kwargs)
        reservations.append((lease, excluded))
        return lease

    monkeypatch.setattr(rotator, "reserve_attempt", track)
    return SimpleNamespace(
        rotator=rotator, store=store, context=context, client=client, probe=probe,
        reservations=reservations, req=GeminiGenerateContentRequest.model_validate(BODY),
    )


async def locked(pool, model=CARBON, aid="a"):
    manager = gemini.Auth403RetryManager()
    ctx = pool.context(aid)
    assert await manager.handle_403(
        gemini.ModelLockedError("locked"), model=model, client=pool.client,
        request_ctx=ctx, generation=gemini._GenerationAttempt(model, 1, ctx=ctx),
    )
    assert manager.excluded_ids == {aid}
    assert not manager.count and not manager.force_recreate_signer


@pytest.mark.parametrize("tier", ["Free", "Pro"])
async def test_downgrade_releases_before_probe_and_switches_on_same_model(pool, tier):
    observations = []

    async def strict(cookies, *, auth_user):
        lease = pool.reservations[0][0]
        observations.append((
            cookies["SAPISID"], auth_user, lease.released, pool.rotator._lock.locked(),
            pool.rotator.get_in_flight(lease.account_id), bool(pool.rotator._model_inflight_toks),
        ))
        return evidence(tier)

    pool.probe.side_effect = strict
    pool.client.errors = [gemini.ModelLockedError("locked")]
    result = await gemini._do_generate_content(CARBON, pool.req, pool.client)
    (first, first_model), (second, second_model) = pool.client.calls
    assert first != second
    assert first_model == second_model == result.modelVersion == f"models/{CARBON}"
    assert observations == [(first, "0", True, False, 0, False)]
    assert [ids for _, ids in pool.reservations] == [set(), {first}]
    assert all(lease.released for lease, _ in pool.reservations)
    assert pool.store.get_account(first).tier == tier
    assert pool.store.get_account(first).tier_checked_at is not None
    assert pool.rotator.state_version == 1
    assert not pool.rotator.is_account_available(first, CARBON)
    assert pool.rotator.is_account_available(first, HELIUM)
    assert not pool.rotator.get_account_stats(first).get_model_daily(CARBON).model_locked_strikes


@pytest.mark.parametrize("tier", [None, "Ultra", "Pro"])
async def test_unknown_or_still_eligible_locks_only_one_model(pool, tier):
    pool.probe.return_value = evidence(tier)
    stats = pool.rotator.get_account_stats("a")
    for strike, delay in enumerate((900, 1800, 7200, 7200), 1):
        await locked(pool, NEON)
        assert stats.get_model_daily(NEON).model_locked_strikes == strike
        assert stats.get_cooldown_remaining(NEON) == pytest.approx(delay, abs=1)
        assert not pool.rotator.is_account_available("a", NEON)
        assert pool.rotator.is_account_available("a", HELIUM)
        assert pool.rotator.is_account_available("b", NEON)
        assert pool.store.get_account("a").tier == (tier or "Ultra")
        assert not stats.auth_errors and not stats.session_expired
    assert pool.probe.await_count == 4


async def test_same_tier_confirmation_precedes_isolation_and_blocks_late_free(pool, monkeypatch):
    assert pool.store.reconcile_account_tier("a", "Ultra", checked_at=90)
    account = pool.store.get_account("a")
    older = TierProbe("a", account.cookie_id, account.auth_user, 100)
    pool.probe.return_value = evidence("Ultra")
    mark = pool.rotator.mark_model_locked

    def check_before_lock(aid, model, reason):
        stamp = account.tier_checked_at
        assert stamp is not None and stamp > older.checked_at
        meta = pool.store.get_auth_path(aid).with_name("meta.json")
        assert json.loads(meta.read_bytes())["tier_checked_at"] == stamp
        registry = json.loads(pool.store._registry_path.read_bytes())
        assert registry["accounts"][aid]["tier_checked_at"] == stamp
        mark(aid, model, reason)

    monkeypatch.setattr(pool.rotator, "mark_model_locked", check_before_lock)
    await locked(pool, NEON)
    assert not older.apply(pool.store, pool.rotator, "Free")
    assert account.tier == "Ultra"
    assert not pool.rotator.is_account_available("a", NEON)


async def test_timeout_is_inconclusive_and_retry_budget_is_shared(pool, monkeypatch):
    assert 0 < model_lock_healing.PROBE_TIMEOUT_SEC <= 4.0
    monkeypatch.setattr(model_lock_healing, "PROBE_TIMEOUT_SEC", 0.01)
    monkeypatch.setattr(gemini, "_retry_limit", lambda: 2)

    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    pool.probe.side_effect = stall
    pool.client.errors = [
        gemini.RequestError(403, "model is locked"), gemini.ModelLockedError("locked"),
    ]
    with pytest.raises(HTTPException) as caught:
        await gemini._do_generate_content(NEON, pool.req, pool.client)
    assert caught.value.status_code == 403
    assert pool.probe.await_count == len(pool.client.calls) == 2
    (first, _), (second, _) = pool.client.calls
    assert first != second and pool.reservations[1][1] == {first}
    for aid in (first, second):
        assert pool.store.get_account(aid).tier == "Ultra"
        assert pool.rotator.get_account_stats(aid).get_cooldown_remaining(NEON) == pytest.approx(900, abs=1)


async def test_singleflight_shares_only_one_account_generation_and_survives_cancellation(pool):
    started = asyncio.Event()
    finish = asyncio.Event()

    async def wait(*args, **kwargs):
        started.set()
        await finish.wait()
        return evidence(None)

    pool.probe.side_effect = wait
    async with asyncio.timeout(2):
        owner = asyncio.create_task(locked(pool))
        await started.wait()
        waiter = asyncio.create_task(locked(pool))
        sibling = asyncio.create_task(locked(pool, NEON))
        other = asyncio.create_task(locked(pool, aid="b"))
        await asyncio.sleep(0)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        finish.set()
        await asyncio.gather(waiter, sibling, other)
    assert pool.probe.await_count == 2
    for aid, model in (("a", CARBON), ("a", NEON), ("b", CARBON)):
        assert pool.rotator.get_account_stats(aid).get_model_daily(model).model_locked_strikes == 1
    assert pool.rotator.is_account_available("b", NEON)


async def test_new_generation_has_independent_flight_and_ignores_late_downgrade(pool):
    started = asyncio.Event()
    finish = asyncio.Event()

    async def change(*args, **kwargs):
        if not started.is_set():
            started.set()
            await finish.wait()
            return evidence("Free")
        return evidence("Pro")

    pool.probe.side_effect = change
    async with asyncio.timeout(2):
        old = asyncio.create_task(locked(pool))
        await started.wait()
        pool.store.get_account("a").cookie_id = "replacement"
        await locked(pool)
        finish.set()
        await old
    assert pool.probe.await_count == 2
    assert pool.store.get_account("a").tier == "Pro"
    assert pool.rotator.state_version == 1
    assert not pool.rotator.get_account_stats("a").get_model_daily(CARBON).model_locked_strikes

@pytest.mark.parametrize("event", [None, ("body", "visible"), ("thinking", "reasoning")])
async def test_stream_retries_only_before_output(pool, event):
    pool.client.errors = [gemini.ModelLockedError("locked")]
    pool.client.before_error = [event] if event else [("usage", {"prompt_tokens": 7})]
    response = await gemini.handle_gemini_generate_content(NEON, pool.req, pool.client, stream=True)
    data = "".join([chunk async for chunk in response.body_iterator])
    assert all(lease.released for lease, _ in pool.reservations)
    if event:
        assert data.count(event[1]) == 1 and '"error"' in data
        assert len(pool.client.calls) == 1
        pool.probe.assert_not_awaited()
    else:
        assert '"error"' not in data and "ok" in data
        (first, model), (second, other_model) = pool.client.calls
        assert first != second and model == other_model == f"models/{NEON}"
        assert pool.reservations[1][1] == {first}
        pool.probe.assert_awaited_once()


@pytest.mark.parametrize("reason", ["disabled", "cookie", "tier", "unavailable"])
async def test_post_stagger_recheck_releases_before_reselection(pool, monkeypatch, reason):
    original = AttemptReservation.wait_for_launch
    waited = []

    async def stagger(lease):
        await original(lease)
        waited.append(lease)
        if len(waited) == 1:
            account = pool.store.get_account(lease.account_id)
            if reason == "disabled":
                account.enabled = False
            elif reason == "cookie":
                account.cookie_id = "replaced"
            elif reason == "tier":
                account.tier = "Free"
            else:
                pool.rotator.mark_model_locked(account.id, NEON)
        else:
            assert waited[0].released

    monkeypatch.setattr(AttemptReservation, "wait_for_launch", stagger)
    await gemini._do_generate_content(NEON, pool.req, pool.client)
    first, second = waited
    assert first.account_id != second.account_id
    assert pool.reservations[1][1] == {first.account_id}
    assert pool.client.calls == [(second.account_id, f"models/{NEON}")]
    assert first.released and second.released
    assert pool.rotator.get_account_stats(first.account_id).total_requests == 0
    assert not pool.rotator._model_inflight_reqs
    pool.probe.assert_not_awaited()


@pytest.mark.parametrize("error", [
    gemini.AccountVerificationRequiredError("verify"),
    gemini.AccountRestrictedError("restricted"),
    gemini.SessionExpiredError("expired"),
    gemini.RequestError(503, "unavailable"),
    gemini.UsageLimitExceeded("slow down"),
    gemini.TransportError("network"),
])
async def test_mixed_failure_switch_preserves_prior_exclusions(pool, monkeypatch, error):
    manager = gemini.Auth403RetryManager()
    manager.excluded_ids.add("a")
    switch = AsyncMock(return_value=True)
    monkeypatch.setattr(gemini, "try_switch_account", switch)
    monkeypatch.setattr("aistudio_api.application.gemini_retry_policy.require_egress", Mock())
    assert await gemini.handle_attempt_exception(
        error, attempt=1, model_path=NEON, normalized_model=NEON,
        request_ctx=pool.context("b"), auth_manager=manager,
    )
    assert switch.await_args.kwargs["excluded_ids"] == {"a"}
    assert switch.await_args.kwargs["model"] == NEON


async def test_concurrent_switch_cannot_reuse_excluded_active_account(pool, monkeypatch):
    pool.store.set_active_account("a", persist=False)
    pool.client.session = SimpleNamespace(active_context=pool.context("a"))
    bind = AsyncMock(return_value=True)
    monkeypatch.setattr(account_orchestrator, "_ensure_bound_account", bind)
    monkeypatch.setattr(account_orchestrator, "_last_switch_time", float("inf"))
    assert await account_orchestrator.try_switch_account(
        model=NEON, failed_account_id="b", immediate=True, excluded_ids={"a"},
    )
    bind.assert_awaited_once_with("c", force_refresh=True)


async def test_stale_unknown_probe_cannot_isolate_new_cookie(pool):
    async def replace(*args, **kwargs):
        pool.store.get_account("a").cookie_id = "fresh"
        return evidence(None)

    pool.probe.side_effect = replace
    await locked(pool)
    assert pool.rotator.state_version == 0
    assert pool.rotator.is_account_available("a", CARBON)


def test_upstream_trailer_without_rotator_preserves_accounting(monkeypatch):
    monkeypatch.setattr(runtime_state, "rotator", None)
    trailer = request_log.upstream_trailer(GenerationTrace(current_tokens=7))
    assert json.loads(trailer.removeprefix(b": zy-upstream-meta ")) == {
        "physical_tokens": 7, "retries": 0,
    }


@pytest.mark.parametrize("include", [True, False])
async def test_sse_trailer_samples_version_after_healing(pool, monkeypatch, include):
    start = pool.rotator.state_version_token()
    first, last = b"data: {}\n\n", b"data: [DONE]\n\n"

    async def stream():
        yield first
        await locked(pool, NEON)
        yield last

    response = SimpleNamespace(
        status_code=200, headers={"content-type": "text/event-stream", HEADER: start},
        body_iterator=stream(),
    )
    monkeypatch.setattr(request_log, "record", Mock(return_value=None))
    await request_log.log_generation_response(
        response, trace=GenerationTrace(attempts=2, previous_tokens=3, current_tokens=7),
        elapsed_ms=1, account=lambda: ("a", None, "Ultra"), credential="", session_key="",
        source="relay", model=NEON, include_upstream_meta=include,
    )
    chunks = [chunk async for chunk in response.body_iterator]
    final = pool.rotator.state_version_token()
    assert response.headers[HEADER] == start != final
    if include:
        trailer = chunks.pop()
        assert trailer.startswith(b": zy-upstream-meta ") and trailer.endswith(b"\n\n")
        assert json.loads(trailer.removeprefix(b": zy-upstream-meta ")) == {
            "physical_tokens": 10, "retries": 1, "pool_state_version": final,
        }
    assert chunks == [first, last]


async def test_version_headers_on_json_stream_errors_and_restart(pool, monkeypatch):
    app = FastAPI()
    app.include_router(routes_openai.router)
    app.include_router(routes_gemini.router)
    app.dependency_overrides[get_client] = lambda: pool.client
    monkeypatch.setattr(routes_openai.moon_upstream, "match_upstream", lambda _: None)
    monkeypatch.setattr(routes_gemini.response_cache, "take", lambda _: None)
    openai = "/v1/chat/completions"
    payload = {"model": NEON, "messages": [{"role": "user", "content": "hello"}]}
    native = f"/v1beta/models/{NEON}:generateContent"
    stream = f"/v1beta/models/{NEON}:streamGenerateContent"
    epoch = pool.rotator.state_epoch
    assert re.fullmatch("[0-9a-f]+", epoch)
    assert pool.rotator.state_version_token() == f"{epoch}:0"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api:
        for path, body in ((openai, payload), (native, BODY)):
            pool.client.errors = [gemini.ModelLockedError("locked")]
            before = pool.rotator.state_version
            response = await api.post(path, json=body)
            assert response.status_code == 200, response.text
            assert response.headers[HEADER] == f"{epoch}:{before + 1}"
        for path, body in ((openai, {**payload, "stream": True}), (stream, BODY)):
            response = await api.post(path, json=body)
            assert response.status_code == 200 and "ok" in response.text
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers[HEADER] == pool.rotator.state_version_token()
        error = await api.post(openai, json=[])
        assert error.status_code == 400 and "error" in error.json()
        assert error.headers[HEADER] == pool.rotator.state_version_token()
        pool.rotator.trigger_region_emergency_stop("test")
        error = await api.post(native, json=BODY)
        assert error.status_code == 503
        assert error.headers[HEADER] == pool.rotator.state_version_token()
        replacement = account_rotator.AccountRotator(pool.store)
        monkeypatch.setattr(runtime_state, "rotator", replacement)
        assert replacement.state_epoch != epoch
        response = await api.post(native, json={})
        assert response.status_code == 422
        assert response.headers[HEADER] == f"{replacement.state_epoch}:0"
