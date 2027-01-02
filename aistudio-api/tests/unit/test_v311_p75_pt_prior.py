"""Offline PT-day benchmarks, model isolation and quota telemetry."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from aistudio_api.application import account_rotator as rot
from aistudio_api.application.rotator_models import CARBON, NoEligibleAccount
from aistudio_api.infrastructure.account.account_store import AccountMeta

NEON = "gemini-4-neon"
HELIUM = "gemini-helium"


class Clock:
    now = datetime(2026, 12, 1, 12, tzinfo=rot.PACIFIC).timestamp()

    def time(self):
        return self.now

    monotonic = time


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(rot, "time", clock)
    monkeypatch.setattr(rot.settings, "persist_rotator", False)
    monkeypatch.setattr(rot._account_store_mod, "is_primary_write_allowed", lambda: True)
    monkeypatch.delenv("AISTUDIO_MIN_LAUNCH_INTERVAL_SEC", raising=False)
    return clock


def pool(*tiers):
    accounts = {
        str(i): AccountMeta(str(i), f"private-{i}", None, "", tier=tier)
        for i, tier in enumerate(tiers or ("Ultra",))
    }
    return rot.AccountRotator(SimpleNamespace(
        list_accounts=lambda: list(accounts.values()), get_account=accounts.get,
    ))


def totals(r, model=NEON):
    return r.get_quota_matrix([model])["pool_totals"][model]


def success(r, n, model=NEON, **kwargs):
    r.record_success("0", model, {"total_tokens": n}, **kwargs)


@pytest.mark.parametrize(("month", "utc_hour"), [(1, 8), (7, 7)])
def test_midnight_recomputes_closing_p75_before_cache_expiry(clock, month, utc_hour):
    midnight = datetime(2026, month, 5, utc_hour, tzinfo=UTC).timestamp()
    clock.now = midnight - 1
    r = pool()
    cold = totals(r)
    assert cold["benchmark_source"] == "cold_default"
    assert cold["benchmark_sample_count"] == 0
    assert cold["sliding_benchmark_tokens"] == 133_333
    for n in (10, 120_000, 160_000, 250_000):
        success(r, n, "pg-gemini-4-neon-high")
    assert r._sliding_benchmark(NEON) == 133_333  # Still inside the PT day's 15s TTL.
    clock.now = midnight
    expected = round((160_000 + 133_333) / 2)
    assert r._sliding_benchmark(NEON) == expected
    for _ in range(3):
        snapshot = totals(r)
        assert snapshot["benchmark_source"] == "prior_blend"
        assert snapshot["benchmark_sample_count"] == 0
        assert snapshot["sliding_benchmark_tokens"] == expected
    bucket = r._benchmarks[NEON]
    assert bucket.pt_date == f"2026-{month:02d}-05"
    assert bucket.samples.maxlen == 128
    assert list(bucket.samples) == [expected] * 12
    assert bucket.prior_count == 12
    assert totals(r, HELIUM)["benchmark_source"] == "cold_default"


@pytest.mark.parametrize(("model", "value", "bounded", "cold"), [
    (NEON, 9_000_000, 300_000, 133_333),
    (CARBON, 9_000_000, 185_536, 133_333),
    (HELIUM, 1, 133_333, 200_000),
])
def test_rollover_clamps_before_blending_and_decays_again(clock, model, value, bounded, cold):
    r = pool()
    success(r, value, model)
    assert r._sliding_benchmark(model) == bounded
    clock.now += 86400
    prior = round((bounded + cold) / 2)
    assert r._sliding_benchmark(model) == prior
    clock.now += 86400
    assert r._sliding_benchmark(model) == round((prior + cold) / 2)
    assert len(r._benchmarks[model].samples) == r._benchmarks[model].prior_count == 12


async def test_late_attempt_and_nonpositive_usage_cannot_contaminate_today(clock):
    r = pool()
    lease = await r.reserve_attempt(NEON, 1, timeout_sec=1)
    assert lease.attempt_pt_date == lease.pt_date == rot.get_pacific_date_key()
    clock.now += 86400
    success(r, 260_000, attempt_pt_date=lease.attempt_pt_date)
    lease.release()
    assert not r._model_inflight_reqs and not r._model_inflight_toks
    assert r.get_account_stats("0").total_success == 0
    success(r, 0)
    success(r, -10)
    r.record_partial_usage("0", NEON, {"total_tokens": 300_000})
    assert totals(r)["benchmark_source"] == "cold_default"
    today = rot.get_pacific_date_key()
    r.record_success("0", NEON, {"prompt_tokens": 90_000, "completion_tokens": 60_000},
                     attempt_pt_date=today)
    success(r, 200_000)
    success(r, 255_000, attempt_pt_date=lease.pt_date)
    assert list(r._benchmarks[NEON].samples) == [150_000, 200_000]
    clock.now += 15
    snapshot = totals(r)
    assert snapshot["benchmark_source"] == "live"
    assert snapshot["benchmark_sample_count"] == 2
    assert snapshot["sliding_benchmark_tokens"] == 200_000


def test_first_write_rolls_over_and_evicts_only_oldest_virtual_samples(clock):
    r = pool()
    success(r, 250_000)
    clock.now += 86400
    for count in range(1, 131):
        success(r, 144_000)
        bucket = r._benchmarks[NEON]
        assert bucket.prior_count == min(12, max(0, 128 - count))
        assert len(bucket.samples) == min(128, 12 + count)
        if count in (1, 116, 117, 127, 128, 129, 130):
            snapshot = totals(r)
            assert snapshot["benchmark_sample_count"] == min(count, 128)
            assert snapshot["benchmark_source"] == ("prior_blend" if count < 128 else "live")
    assert list(bucket.samples) == [144_000] * 128


def test_stale_balance_read_cannot_rewind_todays_window_or_cache(clock):
    r = pool()
    yesterday = rot.get_pacific_date_key()
    success(r, 180_000)
    clock.now += 86400
    success(r, 205_000)
    prior = r._sliding_benchmark(NEON)
    for _ in range(10):
        success(r, 220_000)
    r._balances("0", NEON, "Ultra", yesterday)
    assert r._sliding_benchmark(NEON) == prior
    assert totals(r)["benchmark_sample_count"] == 11
    clock.now += 15
    assert r._sliding_benchmark(NEON) == 220_000


@pytest.fixture
def state_file(clock, tmp_path, monkeypatch):
    path = tmp_path / "rotator.json"
    monkeypatch.setattr(rot, "resolve_rotator_state_file", lambda: path)
    monkeypatch.setattr(rot.settings, "persist_rotator", True)
    return path


def test_restart_before_and_after_rollover_preserves_prior_prefix_and_locks(clock, state_file):
    r = pool()
    success(r, 180_000)
    r.save_state()
    clock.now += 86400
    r = pool()
    prior = round((180_000 + 133_333) / 2)
    assert r._sliding_benchmark(NEON) == prior
    success(r, 210_000)
    r.mark_model_locked("0", CARBON, "probe_unknown")
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["__benchmarks__"][NEON] == {
        "pt_date": rot.get_pacific_date_key(), "samples": [prior] * 12 + [210_000], "prior_count": 12,
    }
    restored = pool()
    assert set(restored._stats) == {"0"}
    assert restored._benchmarks[NEON].to_dict() == data["__benchmarks__"][NEON]
    assert totals(restored)["benchmark_sample_count"] == 1
    assert not restored.is_account_available("0", CARBON)
    assert restored.mark_model_locked("0", CARBON) == 1800
    assert pool().get_account_stats("0").get_model_daily(CARBON).model_locked_strikes == 2


def test_bad_buckets_do_not_break_accounts_or_inject_fake_priors(clock, state_file):
    state_file.write_text(json.dumps({
        "__benchmarks__": {
            NEON: {"pt_date": "2026-11-30", "samples": [None, False, -1, 0, "bad"]},
            CARBON: {"pt_date": "invalid", "samples": [999_999]},
            HELIUM: {"pt_date": rot.get_pacific_date_key(), "samples": [1] * 140, "prior_count": 12},
        },
        "0": {"account_id": "0", "total_success": 17},
    }), encoding="utf-8")
    r = pool()
    assert r.get_account_stats("0").total_success == 17
    assert totals(r)["benchmark_source"] == totals(r, CARBON)["benchmark_source"] == "cold_default"
    assert totals(r, HELIUM)["benchmark_sample_count"] == 128
    assert r._benchmarks[HELIUM].prior_count == 0


async def test_lock_backoff_is_local_even_for_shared_quota_family(clock, monkeypatch):
    r = pool()
    monkeypatch.setattr(rot.AccountStats, "_quota_siblings", lambda self, m: (CARBON, NEON))
    stats = r.get_account_stats("0")
    for strike, seconds in enumerate((900, 1800, 7200, 7200), 1):
        assert r.mark_model_locked("0", "pg-gemini-4-carbon", "probe_unknown") == seconds
        assert r.state_version == strike
        assert stats.get_model_daily(CARBON).model_locked_strikes == strike
        assert not r.is_account_available("0", CARBON)
        assert r.is_account_available("0", NEON) and r.is_account_available("0")
        with pytest.raises(NoEligibleAccount):
            await r.reserve_attempt(CARBON, timeout_sec=1)
        cells = r.get_quota_matrix()["accounts"][0]["models"]
        assert cells[CARBON]["cooldown_remaining"] == cells[CARBON]["model_locked_remaining"] == seconds
        assert cells[CARBON]["model_locked_reason"] == "probe_unknown"
        assert cells[NEON]["cooldown_remaining"] == 0
        assert cells[NEON]["model_locked_reason"] == ""
        clock.now += seconds
        assert r.is_account_available("0", CARBON)
        assert r.healing_summary()["active_model_locks"] == 0
        assert r.get_quota_matrix()["accounts"][0]["models"][CARBON]["model_locked_reason"] == ""


def test_model_lock_does_not_report_an_account_wide_cooldown(clock):
    r = pool()
    r.mark_model_locked("0", NEON)
    row = r.get_account_rows()["0"]
    assert row["is_available"] and row["health_state"] == "healthy"
    assert row["cooldown_remaining"] == 0
    assert row["today_models"][NEON]["cooldown_remaining"] == 900
    assert row["today_models"][NEON]["model_locked_reason"] == "model_locked"
    assert row["today_models"][HELIUM]["model_locked_remaining"] == 0


def test_manual_clear_and_day_reset_keep_quota_deadlines_independent(clock, monkeypatch):
    r = pool()
    monkeypatch.setattr(rot.AccountStats, "_quota_siblings", lambda self, m: (CARBON, NEON))
    clock.now = rot.next_quota_reset_at().timestamp() - 10
    r.mark_model_locked("0", CARBON)
    r.mark_model_locked("0", NEON)
    r.clear_cooldown("0", NEON)
    assert not r.is_account_available("0", CARBON)
    assert r.is_account_available("0", NEON)
    success(r, 100, CARBON)  # A concurrent completion cannot clear isolation.
    assert not r.is_account_available("0", CARBON)
    r.record_rate_limited("0", NEON, message="daily quota", reset_seconds=300)
    assert r.clear_model_lock("0", CARBON)
    assert not r.clear_model_lock("0", CARBON)
    assert not r.is_account_available("0", CARBON)
    r.mark_model_locked("0", CARBON)
    clock.now += 10
    assert r.healing_summary()["active_model_locks"] == 0
    row = r.get_account_stats("0").get_model_daily(CARBON)
    assert (row.model_locked_until, row.model_locked_strikes, row.model_locked_reason) == (0, 0, "")
    assert row.cooldown_until == clock.now + 290
    assert not r.is_account_available("0", CARBON)


def test_confirmed_reconcile_only_unlocks_models_admitted_by_upgrade(clock):
    r = pool("Free")
    r.mark_model_locked("0", CARBON, "private reason")
    r.mark_model_locked("0", NEON)
    version = r.state_version
    r.record_tier_reconcile("0", "Free", None)
    assert r.healing_summary()["reconciled_count"] == 0
    r.record_tier_reconcile("0", "Free", "Free")
    assert r.state_version == version
    account = r._store.get_account("0")
    account.tier = "Pro"
    r.record_tier_reconcile("0", "Free", "Pro")
    assert r.is_account_available("0", NEON)
    assert r.get_account_stats("0").get_model_daily(CARBON).model_locked_strikes == 1
    account.tier = "Free"
    r.record_tier_reconcile("0", "Pro", "Free", checked_at=clock.now - 1)
    assert not r.is_account_available("0", NEON)
    assert r.is_account_available("0", HELIUM)
    assert r.state_version == version + 2
    assert r.get_quota_matrix()["healing_summary"] == {
        "reconciled_count": 3, "auto_upgrades": 1, "auto_downgrades": 1,
        "active_model_locks": 1, "last_reconcile_at": clock.now - 1,
    }
    account.tier = "Ultra_20X"
    r.record_tier_reconcile("0", "Free", "Ultra_20X")
    assert r.is_account_available("0", CARBON)
    assert r.healing_summary()["active_model_locks"] == 0


def test_version_advances_on_auth_invalidation_and_clears(clock):
    r = pool()
    for action in (
        lambda: r.record_auth_error("0"),
        lambda: r.record_session_expired("0"),
        lambda: r.record_verification_required("0"),
        lambda: r.clear_cooldown("0", clear_auth_flags=True),
        lambda: r.mark_model_locked("0", NEON),
        lambda: r.clear_model_lock("0", NEON),
        lambda: r.clear_all_cooldowns(),
        r.bump_state_version,
    ):
        previous = r.state_version
        action()
        assert r.state_version == previous + 1


async def test_matrix_tracks_physical_duals_even_if_owner_becomes_ineligible(clock, monkeypatch):
    monkeypatch.setenv("AISTUDIO_MIN_LAUNCH_INTERVAL_SEC", "2.5")
    r = pool("Ultra", "Ultra_20X", "Pro", "Free")
    leases = [await r.reserve_attempt(CARBON, 10, timeout_sec=1) for _ in range(3)]
    try:
        matrix = r.get_quota_matrix()
        assert matrix["launch_stagger_sec"] == leases[0].interval == 2.5
        assert "carbon_dual_max" not in matrix["pool_totals"][NEON]
        carbon = matrix["pool_totals"][CARBON]
        assert carbon["carbon_dual_active"] == carbon["carbon_dual_max"] == 1
        owner = leases[-1].account_id
        r.mark_model_locked(owner, CARBON)
        carbon = totals(r, CARBON)
        assert carbon["carbon_dual_active"] == 1 and carbon["carbon_dual_max"] == 0
        assert r.is_account_available(owner, NEON)
    finally:
        for lease in leases:
            lease.release()
    assert totals(r, CARBON)["carbon_dual_active"] == 0


def test_matrix_axes_follow_both_remaining_balances_and_reservations(clock):
    r = pool("Free")
    assert totals(r, HELIUM)["bottleneck_axis"] == "balanced"
    assert totals(r, CARBON)["bottleneck_axis"] == "exhausted"
    success(r, 1, HELIUM)
    success(r, 1, HELIUM)
    assert totals(r, HELIUM)["bottleneck_axis"] == "requests"
    day = rot.get_pacific_date_key()
    r.acquire_model_inflight("0", HELIUM, attempt_pt_date=day, est_tokens=2_000_000)
    assert totals(r, HELIUM)["bottleneck_axis"] == "tokens"
    r.acquire_model_inflight("0", HELIUM, attempt_pt_date=day, est_tokens=8_000_000)
    assert totals(r, HELIUM)["bottleneck_axis"] == "exhausted"
