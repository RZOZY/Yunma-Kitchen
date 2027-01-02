"""Offline V3.1 admission, settlement and 65-hour distribution replay."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from aistudio_api.application import (
    account_orchestrator as orchestrator,
    account_rotator as rot,
    api_service_gemini as svc,
    rotator_models,
)
from aistudio_api.application.rotator_matrix import WaterBalance
from aistudio_api.application.rotator_models import CARBON, QuotaExhausted
from aistudio_api.application.rotator_scoring import waterfilling_utility
from aistudio_api.infrastructure.account.account_store import AccountMeta
from aistudio_api.infrastructure.gateway import model_defaults

NEON = "gemini-4-neon"
HELIUM = "gemini-helium"


class Clock:
    now = datetime(2026, 12, 1, tzinfo=rot.PACIFIC).timestamp()

    def time(self):
        return self.now

    monotonic = time


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(rot, "time", clock)
    monkeypatch.setattr(rotator_models, "time", clock)
    return clock


@pytest.fixture
def pool(monkeypatch, clock):
    monkeypatch.setattr(rot.settings, "persist_rotator", False)
    monkeypatch.setattr(rot.settings, "min_launch_interval_sec", 0.0)
    monkeypatch.setattr(rot._account_store_mod, "is_primary_write_allowed", lambda: True)
    # Use the actual shipped defaults instead of conftest's legacy sticky policy.
    root = Path(__file__).resolve().parents[2]
    cfg = model_defaults.get_configured_rotator_settings(root / "defaults/config.yaml")
    assert cfg["strategy"] == "waterfilling_2d"
    assert cfg["per_account_concurrency"] == cfg["ultra_per_account_concurrency"] == 3
    monkeypatch.setattr(model_defaults, "get_configured_rotator_settings", lambda: cfg)

    def make(ultras=1, pros=0):
        accounts = {
            aid: AccountMeta(aid, aid, None, "", tier=tier)
            for tier, count in (("Ultra", ultras), ("Pro", pros))
            for i in range(count)
            for aid in [f"{tier[0]}{i}"]
        }
        store = SimpleNamespace(
            list_accounts=lambda: list(accounts.values()), get_account=accounts.get,
            is_cookie_generation_current=lambda aid, cookie: aid in accounts,
        )
        r = rot.AccountRotator(store)
        monkeypatch.setattr(svc.runtime_state, "rotator", r)
        monkeypatch.setattr(svc.runtime_state, "account_service", store)
        return r

    return make


def assert_empty(r):
    assert not r._in_flight and not r._carbon_in_flight
    assert not r._model_inflight_reqs and not r._model_inflight_toks
    assert not r._generation_queue.waiters


async def test_reserved_trunk_and_pro_capacity(pool):
    r = pool()
    n, h = await asyncio.gather(r.reserve_attempt(NEON, 50), r.reserve_attempt("4he", 60))
    queued = asyncio.create_task(r.reserve_attempt(NEON, 70))
    await asyncio.sleep(0)
    assert not queued.done()
    c = await r.reserve_attempt("models/pg-gemini-4-carbon-high", 80, timeout_sec=0.2)
    lanes = {"active": 3, "active_carbon": 1, "active_non_carbon": 2, "limit": 3}
    matrix = r.get_quota_matrix()
    row = r.get_account_rows()["U0"]
    assert matrix["accounts"][0]["lanes"] == row["lanes"] == lanes
    cell = matrix["accounts"][0]["models"][NEON]
    assert cell["water_level_h"] == row["today_models"][NEON]["water_level_h"] == 99
    assert cell["sliding_benchmark_tokens"] == matrix["pool_totals"][NEON]["sliding_benchmark_tokens"]
    c.release()
    await asyncio.sleep(0)
    assert not queued.done()  # only the trunk became free
    n.release()
    (await asyncio.wait_for(queued, 0.5)).release()
    h.release()
    assert_empty(r)

    r = pool(0, 1)
    leases = await asyncio.gather(*(r.reserve_attempt(NEON, 123) for _ in range(3)))
    with pytest.raises(TimeoutError):
        await r.reserve_attempt(HELIUM, 1, timeout_sec=0)
    assert r.get_in_flight("P0") == 3
    for lease in leases:
        lease.release()
    assert_empty(r)


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
async def test_carbon_first_pass_dual_cap_and_wakeup(pool, count):
    r = pool(count + 1)
    r.get_account_stats(f"U{count}").verification_required = True
    leases = [await r.reserve_attempt(CARBON, 100) for _ in range(count)]
    assert len({lease.account_id for lease in leases}) == count
    extras = [await r.reserve_attempt(CARBON, 100) for _ in range(count // 2)]
    assert len({lease.account_id for lease in extras}) == count // 2
    queued = asyncio.create_task(r.reserve_attempt(CARBON, 100))
    await asyncio.sleep(0)
    assert not queued.done()
    # An unrelated release wakes the queue but cannot authorize another dual.
    other = await r.reserve_attempt(NEON, 10)
    other.release()
    await asyncio.sleep(0)
    assert not queued.done()
    single = next(lease for lease in leases if r._carbon_in_flight[lease.account_id] == 1)
    single.release()
    resumed = await asyncio.wait_for(queued, 0.5)
    assert resumed.account_id == single.account_id
    assert sum(x == 2 for x in r._carbon_in_flight.values()) == count // 2
    for lease in [*leases, *extras, resumed]:
        lease.release()
    assert_empty(r)


async def test_priority_and_eligibility_recomputed_on_wakeup(pool):
    r = pool(2)
    leases = [await r.reserve_attempt(CARBON) for _ in range(3)]
    filler = [await r.reserve_attempt(NEON) for _ in range(3)]
    ordinary = asyncio.create_task(r.reserve_attempt(NEON))
    carbon = asyncio.create_task(r.reserve_attempt(CARBON))
    await asyncio.sleep(0)
    assert not ordinary.done() and not carbon.done()
    leases[-1].release()
    new = await asyncio.wait_for(carbon, 0.5)
    assert not ordinary.done()
    r.get_account_stats("U1").session_expired = True
    new.release()
    retry = asyncio.create_task(r.reserve_attempt(CARBON))
    await asyncio.sleep(0)
    assert not retry.done()  # U_elig fell to 1
    retry.cancel()
    with pytest.raises(asyncio.CancelledError):
        await retry
    for lease in [*leases, *filler]:
        lease.release()
    (await asyncio.wait_for(ordinary, 0.5)).release()
    assert_empty(r)


async def test_atomic_daily_axes_release_and_rollover(pool, clock):
    r = pool(0, 1)
    daily = r.get_account_stats("P0").get_model_daily(NEON)
    daily.total_tokens = 15_000_000 - 100
    first = await r.reserve_attempt("pg-gemini-4-neon-low", 70)
    key = (first.pt_date, "P0", NEON)
    assert r._model_inflight_reqs == {key: 1}
    assert r._model_inflight_toks == {key: 70}
    with pytest.raises(TimeoutError):
        await r.reserve_attempt(NEON, 31, timeout_sec=0)
    with pytest.raises(QuotaExhausted):
        await r.reserve_attempt(NEON, 101)
    daily.success = 49
    with pytest.raises(TimeoutError):
        await r.reserve_attempt(NEON, 1, timeout_sec=0)
    clock.now += 86400
    second = await r.reserve_attempt(NEON, 111)
    assert first.pt_date != second.pt_date
    first.release()
    first.release()
    assert r.get_in_flight("P0") == 1
    assert r._model_inflight_toks == {(second.pt_date, "P0", NEON): 111}
    assert r.get_account_stats("P0").get_model_daily(NEON).success == 0
    second.release()
    assert_empty(r)


async def test_simultaneous_attempts_contend_for_last_tokens(pool):
    r = pool(0, 1)
    row = r.get_account_stats("P0").get_model_daily(NEON)
    row.total_tokens = 15_000_000 - 120_000
    tasks = [asyncio.create_task(r.reserve_attempt(NEON, 120_000)) for _ in range(3)]
    await asyncio.sleep(0)
    assert sum(t.done() for t in tasks) == 1
    first = tasks[0].result()
    assert r.get_in_flight("P0") == 1
    assert r.get_quota_matrix()["pool_totals"][NEON]["inflight_toks"] == 120_000
    # A failed first request returns the quota. A settled second consumes it.
    first.release()
    second = await asyncio.wait_for(tasks[1], 0.5)
    r.record_success("P0", NEON, {"total_tokens": 120_000}, attempt_pt_date=second.pt_date)
    second.release()
    with pytest.raises(QuotaExhausted):
        await asyncio.wait_for(tasks[2], 0.5)
    assert_empty(r)


async def test_launch_stagger_and_late_signer(pool, clock, monkeypatch):
    r = pool(0, 2)
    monkeypatch.setattr(rot.settings, "min_launch_interval_sec", 4.0)
    start = clock.now
    leases = await asyncio.gather(*(
        r.reserve_attempt(NEON, 1, target_account_id="P0") for _ in range(3)
    ))
    assert [l.launch_at - start for l in leases] == [0, 4, 8]
    other = await r.reserve_attempt(NEON, 1)
    assert other.account_id == "P1" and other.launch_at == start
    other.release()
    sleeps = []

    async def advance(seconds):
        assert not r._lock.locked() and not orchestrator._get_switch_lock().locked()
        sleeps.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(rotator_models, "asyncio", SimpleNamespace(sleep=advance))
    # First signer misses its planned instant by 2s. Neither later signer may catch up.
    clock.now += 2
    for lease in leases:
        await lease.wait_for_launch()
        lease.release()
    assert sleeps == [4, 4]
    assert clock.now == start + 10
    assert_empty(r)


async def test_sliding_p75_and_closed_form(pool, clock):
    r = pool(1, 1)
    assert r._sliding_benchmark(NEON) == 133_333
    for total in (10, 120_000, 160_000, 250_000):
        r.record_success("P0", NEON, {"total_tokens": total})
    clock.now += 14
    assert r._sliding_benchmark(NEON) == 133_333
    clock.now += 1
    assert r._sliding_benchmark(NEON) == 160_000
    assert r._sliding_benchmark(HELIUM) == 200_000
    for value, clamped in [(2_000_000, 300_000), (1, 133_333)]:
        for _ in range(128):
            r.record_success("P0", NEON, {"total_tokens": value})
        clock.now += 15
        assert r._sliding_benchmark(NEON) == clamped

    balance = WaterBalance(12, 600_000, 150_000)
    # H 4 -> 2, L 5 -> 2, one large request and two occupied lanes.
    assert waterfilling_utility(balance, 300_000, 2) == pytest.approx(2 - .35 - .25 * 2 - .4 * 2 / 3)
    assert waterfilling_utility(balance, 60_000, 0) == pytest.approx(3.6 - .25)


@pytest.mark.parametrize("fault", ["signing", "cancel", "timeout", 401, 403, 429])
async def test_attempt_owns_lane_before_signing_and_releases_on_fault(pool, monkeypatch, fault):
    r = pool(1, 1)
    ctx = svc.SessionContext(account_id="U0", tier="Ultra")
    auth = svc.Auth403RetryManager()
    state = svc._GenerationAttempt(NEON, 12345)

    async def bind(lease):
        assert lease.account_id == "U0"
        return ctx

    async def sign(*args, **kwargs):
        assert not r._lock.locked()
        assert r._model_inflight_toks == {(state.pt_date, "U0", NEON): 12345 + 2048}
        if fault == "signing":
            raise ValueError("proof failed")
        return SimpleNamespace(ctx=ctx, rpc_dispatched=True)

    monkeypatch.setattr(svc, "bind_reserved_account", bind)
    monkeypatch.setattr(svc, "_prepare_content_request", sign)
    monkeypatch.setattr(svc, "_bind_request_account_log", lambda ctx: None)
    error = {"signing": ValueError, "cancel": asyncio.CancelledError, "timeout": TimeoutError}
    with pytest.raises(error.get(fault, svc.RequestError)) as failure:
        async with state.open(0, None, auth, normalized=SimpleNamespace(max_tokens=2048)):
            assert r._model_inflight_reqs == {(state.pt_date, "U0", NEON): 1}
            if isinstance(fault, int):
                raise svc.RequestError(fault)
            raise error[fault]()
    assert_empty(r)
    if isinstance(fault, int):
        # Exercise the actual switch policy, faking only the session handoff and I/O.
        store = r._store
        store.get_active_account = lambda: store.get_account("U0")
        store.get_account_auth_path = lambda aid: None
        monkeypatch.setattr(svc.runtime_state, "client", SimpleNamespace(session=object()))
        monkeypatch.setattr(type(svc.runtime_state), "record", lambda *args, **kwargs: None)
        monkeypatch.setattr(orchestrator, "_last_switch_time", 0.0)
        monkeypatch.setattr(orchestrator, "_clone_active_session_context",
                            lambda: svc.SessionContext(account_id="P0", tier="Pro"))

        async def switch(aid, **kwargs):
            assert_empty(r)
            assert aid == "P0"
            return True

        monkeypatch.setattr(orchestrator, "_ensure_bound_account", switch)
        assert await svc.handle_attempt_exception(
            failure.value, attempt=1, model_path=NEON, normalized_model=NEON,
            request_ctx=ctx, generation=state, auth_manager=auth,
        )
        retry = await r.reserve_attempt(NEON, 12345)
        assert retry.account_id == "P0"
        retry.release()
        assert_empty(r)


async def test_cancel_during_stagger(pool, monkeypatch):
    r = pool()
    monkeypatch.setattr(rot.settings, "min_launch_interval_sec", 4.0)
    first = await r.reserve_attempt(NEON, 123)
    first.release()

    async def launch():
        async with orchestrator.acquire_account_generation_slot("U0", model=NEON):
            pytest.fail("stagger was skipped")

    task = asyncio.create_task(launch())
    await asyncio.sleep(0)
    assert r.get_in_flight("U0") == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert_empty(r)


async def test_token_axis_and_drip_change_dispatch(pool):
    r = pool(1, 1)
    daily = r.get_account_stats("U0").get_model_daily(NEON)
    daily.total_tokens = 13_333_333 - 6_700_000
    # H_U is slightly above 50 but a large request costs more than one unit of H.
    small = await r.reserve_attempt(NEON, 20_000)
    assert small.account_id == "U0"
    small.release()
    large = await r.reserve_attempt(NEON, 200_000)
    assert large.account_id == "P0"
    large.release()
    daily.total_tokens = 0
    daily.drip_mode = True
    penalized = await r.reserve_attempt(NEON, 20_000)
    assert penalized.account_id == "P0"
    penalized.release()
    assert_empty(r)


async def test_65h_offline_distribution_replay(pool, clock):
    """Synthetic hourly histogram, with a large-token tail and two full PT days."""
    r = pool(1, 1)
    start = clock.now
    hourly = (3, 2, 2, 1, 1, 2, 3, 5, 7, 8, 8, 9, 10, 7, 6, 7, 8, 9, 10, 11, 10, 9, 7, 5)
    sizes = (800, 2400, 7900, 16000, 33000, 48000, 82000, 119000, 145000, 195000)
    # Scale hourly weights to one full pool-day per model. Keep the final day partial.
    daily = {NEON: 150, HELIUM: 250, CARBON: 150}
    assignments = {model: [] for model in daily}
    for hour in range(65):
        h = hour % 24
        if h == 0:
            assignments = {model: [] for model in daily}
        events = []
        for model, capacity in daily.items():
            begin = len(assignments[model])
            end = sum(hourly[:h + 1]) * capacity // sum(hourly)
            for index in range(begin, end):
                second = 3600 * (index - begin) / (end - begin)
                size = sizes[(index * 7 + hour) % len(sizes)]
                events.append((second, model, min(size, 120_000) if model == CARBON else size))
        for second, model, size in sorted(events):
            clock.now = start + hour * 3600 + second
            seq = assignments[model]
            lease = await r.reserve_attempt(model, size, timeout_sec=0.5)
            seq.append(lease.account_id)
            r.record_success(lease.account_id, model, {"total_tokens": size + 3000},
                             attempt_pt_date=lease.pt_date)
            lease.release()
            if model == CARBON:
                assert lease.account_id == "U0"
            elif len(seq) <= 50:
                assert lease.account_id == "U0"  # shave the initial 50-request lead
            else:
                gap = seq.count("U0") - seq.count("P0")
                assert abs(gap - 50) <= 1
        clock.now = start + (hour + 1) * 3600 - 1
        if h == 23:
            matrix = r.get_quota_matrix()
            for model, seq in assignments.items():
                assert len(seq) == daily[model]
                assert matrix["pool_totals"][model]["effective_remaining"] == 0
                if model != CARBON:
                    assert set(seq[-2:]) == {"U0", "P0"}
    assert_empty(r)
