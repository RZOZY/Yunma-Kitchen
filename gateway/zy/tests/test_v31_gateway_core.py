"""Offline single-node gateway checks with isolated stores and mocked upstreams."""
import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, uuid5

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import time_utils
from gateway.zy.local_runtime import LocalRuntime
from gateway.zy import admin_auth, buckets, db, discord_auth, routes, token_estimator as tokens
from gateway.zy._db.admin_settings import QuotaSettingsLocked
from gateway.zy._db.capacity import with_account_tiers
from gateway.zy._routes.admin_accounts import _reference_rows
from gateway.zy.identity import member_token
from gateway.zy.lottery_engine import DEFAULT_FALLBACK_DAILY_POOLS
from gateway.zy.tests.matrix_samples import allow_tw_egress, sample_capacity
from gateway.zy.tests.test_dual_node_backend import ROOT, admin, assert_private, configure_gateway

DID = "123456789012345678"
CARBON = tokens.CARBON
NEON = "pg-gemini-4-neon"
HELIUM = "pg-gemini-helium"
OLD = "pg-gemini-3.1-pro-preview"
LOCKED = "并发与模型配额已由系统硬表托管，无需手工修改"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def store(tmp_path, monkeypatch):
    configure_gateway(tmp_path, monkeypatch)
    result = db.ZyStore(tmp_path / "test.db", data_dir=tmp_path)
    result.set_settings({"public_base_url": "https://charity.example.org"})
    monkeypatch.setattr(routes, "get_store", lambda: result)
    monkeypatch.setattr(db, "_GLOBAL_STORE", result)
    allow_tw_egress(result)
    return result


def member(store, bid=HELIUM, *, now=None, quota=10):
    now = time.time() if now is None else now
    _, key = store.issue_or_get_discord_key(discord_id=DID, username="member")
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grants(pt_date,window_idx,discord_id,bucket_id,granted_quota,
                        expires_at,audit_status) VALUES(?,0,?,?,?,?,'exempt_manual')""",
                     (db.pt_date_key(now), DID, bid, quota, now + 3600))
    return key


def matrix(remaining=100, **fields):
    return {**dict(limit=200, remaining=remaining, effective_remaining=remaining,
                   settled_effective_remaining=remaining, available_accounts=1, eligible_accounts=2),
            **fields}


def capacity(store, bid, ts):
    with closing(store._connect()) as conn:
        return store.pool_capacity(conn, bid, ts)


def app_for(upstream):
    app = FastAPI()
    app.include_router(routes.build_zy_router(
        get_http_client=lambda: upstream, require_admin_api=lambda _: None,
        admin_cookie_ok=lambda _: True, get_admin_csrf=lambda _: "",
        get_upstream_url=lambda: "https://upstream.test", get_upstream_admin_token=lambda: "",
        is_https_request=lambda _: False,
    ))
    return app


@pytest.mark.anyio
async def test_restart_clears_fence_and_preserves_local_mfa_and_backup(store, tmp_path, monkeypatch):
    member(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("INSERT INTO gateway_local VALUES('fenced','1'),('epoch','9')")
        conn.execute("INSERT OR REPLACE INTO system_settings(key,value) VALUES('cluster_primary_node','other')")
        conn.execute("INSERT INTO admin_passkeys(id,public_key_b64,sign_count) VALUES('device','test',7)")
    monkeypatch.setenv("GATEWAY_PEER_URL", "https://other.test")
    monkeypatch.setenv("GATEWAY_PEER_SECRET", "unused-peer-secret")
    monkeypatch.setenv("GATEWAY_PEER_ROLE", "secondary")
    restored = db.ZyStore(store.db_path, data_dir=tmp_path)
    peer = restored.peer
    assert not restored.get_setting("cluster_primary_node")
    assert isinstance(peer, LocalRuntime) and peer.mode == "standalone"
    assert not peer.enabled and not peer.is_fenced
    assert peer.current_write_epoch == 9 and peer.is_draw_primary() and peer.is_auth_primary()
    with closing(restored._connect()) as conn, conn:
        assert not conn.execute("SELECT 1 FROM gateway_local WHERE key='fenced'").fetchone()
        conn.execute("INSERT INTO gateway_local VALUES('fenced','1')")
    peer.load_epoch()
    assert not peer.is_fenced
    assert not hasattr(peer, "promote") and not hasattr(peer, "fetch_remote_telemetry")
    assert (await admin_auth.auth_state(restored))["has_passkey"] == "1"
    assert restored.is_admin_2fa_active()
    assert restored.list_admin_passkeys()[0]["sign_count"] == 7
    with pytest.raises(admin_auth.AuthDenied) as denied:
        await admin_auth.change(restored, 1, remove_key="device")
    assert denied.value.response.status_code == 409
    backup = restored.hot_backup(tmp_path / "backup.db")
    with closing(sqlite3.connect(backup)) as conn:
        assert conn.execute("SELECT status FROM quota_grants").fetchone() == ("active",)
        assert conn.execute("SELECT id FROM admin_passkeys").fetchone() == ("device",)


@pytest.mark.parametrize("epoch", [1, 9])
def test_migrated_carbon_reservation_recovered_on_standalone_boot(store, tmp_path, epoch):
    ts = time.time()
    key = member(store, CARBON, now=ts)["key_value"]
    store.save_matrix_snapshots({CARBON: matrix(available_lanes=3)}, now=ts)
    opts = dict(now=ts, check_rpm=False, _budget=(1, 1))
    lease = store.acquire_quota_slot(key, CARBON, **opts).reservation
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET origin_node='previous',origin_boot_seq=99,write_epoch=?", (epoch,))
    restored = db.ZyStore(store.db_path, data_dir=tmp_path)
    assert not restored.peer.enabled
    allow_tw_egress(restored)
    assert restored.acquire_quota_slot(key, CARBON, **opts).error_type == "user_carbon_inflight"
    for _ in range(2):
        restored.peer.start_boot()
        restored.peer.close_boot()
    pool = capacity(restored, CARBON, ts)
    assert pool["active_reserved_slots"] == 0
    with closing(restored._connect()) as conn:
        row = conn.execute("SELECT state,cost FROM quota_grant_leases WHERE lease_id=?", (lease.lease_id,)).fetchone()
        assert tuple(row) == ("released", 0)
        assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (0, 0)
        assert not conn.execute("SELECT 1 FROM upstream_attempt_events").fetchone()
    retry = restored.acquire_quota_slot(key, CARBON, **opts)
    assert retry.allowed
    restored.release_quota_slot(retry.reservation)


@pytest.mark.anyio
async def test_standalone_boot_leaves_foreign_pending_settlement_for_single_replay(store, tmp_path):
    key = member(store)["key_value"]
    store.save_matrix_snapshots({HELIUM: matrix(available_lanes=3)})
    lease = store.acquire_quota_slot(key, HELIUM, _budget=(1, 1)).reservation
    payload = dict(lease_id=lease.lease_id, state="committed", total_tokens=100)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET origin_node='old',write_epoch=9")
        conn.execute("INSERT INTO pending_settlements VALUES(?,?)", (lease.lease_id, json.dumps(payload)))
    restored = db.ZyStore(store.db_path, data_dir=tmp_path)
    restored.peer.start_boot()
    try:
        with closing(restored._connect()) as conn:
            assert conn.execute("SELECT state FROM quota_grant_leases").fetchone()[0] == "reserved"
        await restored.peer.retry_settlements()
        await restored.peer.retry_settlements()
        with closing(restored._connect()) as conn:
            assert not conn.execute("SELECT 1 FROM pending_settlements").fetchone()
            assert conn.execute("SELECT state FROM quota_grant_leases").fetchone()[0] == "committed"
            assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (1, 1)
    finally:
        restored.peer.close_boot()


@pytest.mark.parametrize("replay", ["legacy", "literal", "new", "clock", "fresh"])
def test_decay_replay_advances_both_clocks_and_next_due(store, replay):
    member(store)
    ts = 1_800_000_000.25
    day = db.pt_date_key(ts)
    legacy = f"decay:{DID}:{ts:.6f}"
    uid = uuid5(NAMESPACE_URL, f"decay:{DID}:{day}:{int(ts)}").hex
    with closing(store._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE discord_users SET penalty_stacks=3,last_violation_at=?,last_decay_at=?",
                     (ts - 72 * 3600, ts if replay == "clock" else 0))
        if replay in ("legacy", "literal", "new"):
            event = {"legacy": uuid5(NAMESPACE_URL, legacy).hex, "literal": legacy, "new": uid}[replay]
            conn.execute("""INSERT INTO penalty_events(uid,discord_id,pt_date,reason_code,delta_stacks,stacks_after)
                            VALUES(?,?,?,'auto_decay',-1,3)""", (event, DID, day))
        expected = 2 if replay == "fresh" else 3
        for _ in range(2):
            assert store._apply_penalty_delta_locked(conn, discord_id=DID, pt_date=day,
                reason_code="auto_decay", delta_stacks=-1, snapshot="", ts=ts) == expected
        if replay == "fresh":
            assert conn.execute("SELECT uid FROM penalty_events").fetchone()[0] == uid
        for table in ("discord_users", "user_standing_ledger"):
            assert tuple(conn.execute(f"SELECT penalty_stacks,last_decay_at FROM {table}").fetchone()) == (expected, ts)
        if replay != "clock":
            conn.execute("UPDATE discord_users SET last_decay_at=0")
            conn.execute("UPDATE user_standing_ledger SET last_decay_at=0")
        store._decay_locked(conn, ts + 86400)
        store._decay_locked(conn, ts + 86400)
        assert tuple(conn.execute("SELECT penalty_stacks,last_decay_at FROM discord_users").fetchone()) == (
            expected - 1, ts + 86400)
        assert conn.execute("SELECT COUNT(*) FROM penalty_events").fetchone()[0] == (1 if replay == "clock" else 2)


def test_retire_old_grants_cancel_pending_and_seed_once(store):
    member(store, OLD)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE model_buckets SET id=? WHERE id=?", (OLD, HELIUM))
        conn.execute("UPDATE system_settings SET value='999' WHERE key='carbon_ticket_tokens'")
        conn.execute("""INSERT INTO lottery_applications(pt_date,window_idx,discord_id,bucket_id,requested_quota)
                     VALUES(?,1,?,?,10)""", (db.pt_date_key(), DID, OLD))
    for _ in range(2):
        store._init_db()
    assert [b["id"] for b in store.list_buckets()] == [CARBON, NEON, HELIUM]
    assert set(DEFAULT_FALLBACK_DAILY_POOLS) == tokens.GOVERNED == {CARBON, NEON, HELIUM}
    assert store.get_setting("carbon_ticket_tokens") == "80000"
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT status,audit_status FROM quota_grants").fetchone()) == (
            "expired", "exempt_retired")
        assert conn.execute("SELECT status FROM lottery_applications").fetchone()[0] == "cancelled"
        assert not conn.execute("SELECT 1 FROM model_buckets WHERE id=?", (OLD,)).fetchone()
    for alias in ("4he", "gemini-4-helium", "models/pg-gemini-helium-xhigh"):
        assert buckets.resolve_bucket(alias) == HELIUM and tokens.governed_model(alias)
    assert buckets.is_retired_ai_studio_model(OLD)
    assert discord_auth.PORTAL_PAGES == ("lottery", "arena", "ticket", "models", "records", "profile", "guide")
    refs = {r["model_id"]: r for r in _reference_rows({})}
    assert refs[HELIUM]["editable"]["free"]["daily_token_limit"] == 10_000_000
    assert refs[NEON]["editable"]["ultra"]["daily_token_limit"] == 13_333_333


def test_segmented_estimate_and_immutable_units():
    text = "abc中de。あカ한Ａ😀é"
    assert tokens.estimate_input_tokens({"messages": [{"content": text}]}) == 2 + 6 + 4
    assert tokens.estimate_input_tokens({"contents": [{"parts": [{"text": text}]}]}, "gemini") == 12
    assert tokens.estimate_input_tokens({"prompt": "12345"}) == 2
    assert tokens.POOL_MIN_BM == {"carbon": 133333, "neon_pro": 133333}
    assert tokens.THRESHOLDS == {"carbon_ticket_tokens": 80000, "carbon_hard_max": 120000,
                                 "neon_pro_ticket_tokens": 100000, "neon_pro_hard_max": 200000}
    assert tokens.thresholds({"carbon_tier1_max": 1})["carbon_ticket_tokens"] == 80000


@pytest.mark.anyio
async def test_admin_quota_routes_and_settings_are_read_only(store):
    calls = []

    def upstream(req):
        calls.append((req.method, req.url.path))
        return httpx.Response(200, json=dict(ok=True, capacity={"limit": 3}, runtime={}, tier_quotas={}))

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as remote:
        transport = httpx.ASGITransport(app=app_for(remote))
        async with httpx.AsyncClient(transport=transport, base_url="http://local.test") as client:
            for path in ("pool-capacity", "tier-quotas"):
                url = "/__zy/admin/" + path
                res = await client.put(url, content=b"invalid")
                assert res.status_code == 403 and res.json()["detail"] == LOCKED
                assert (await client.get(url)).status_code == 200
            for field in ("carbon_ticket_tokens", "neon_pro_hard_max", "carbon_tier1_max", "pool_capacity_json"):
                patch = {"site_tagline": "must roll back", field: 1}
                with pytest.raises(QuotaSettingsLocked, match=LOCKED):
                    store.set_settings(patch)
                res = await client.post("/__zy/admin/settings", json=patch)
                assert res.status_code == 403 and res.json()["detail"] == LOCKED
            assert not store.get_setting("site_tagline")
    assert calls == [("GET", "/rotation/capacity"), ("GET", "/rotation/tier-quotas")]


@pytest.mark.parametrize("bid,seconds,lanes,cap", [
    (CARBON, 91, 2, 3), (NEON, 31, 7, 8), (HELIUM, 1, 7, 7),
])
def test_time_capacity_by_tier_and_both_axes(store, bid, seconds, lanes, cap):
    ts = db.next_pt_midnight_ts(time.time()) - seconds
    snapshot = matrix(100, available_accounts=3, eligible_accounts=4, available_pro_accounts=1,
                      available_ultra_accounts=2, token_limit=1000, tokens_used=250)
    store.save_matrix_snapshots({bid: snapshot}, now=ts, shared_paid_non4c_lanes=lanes if bid != CARBON else 0)
    pool = capacity(store, bid, ts)
    assert pool["available_lanes"] == lanes
    assert pool["physical_headroom"] == pool["time_cap"] == cap
    assert (pool["limit"], pool["used"], pool["req_remaining_pct"]) == (200, 100, 50)
    assert (pool["token_limit"], pool["tokens_used"], pool["tokens_remaining"], pool["token_remaining_pct"]) == (
        1000, 250, 750, 75)
    assert (pool["available_accounts"], pool["eligible_accounts"]) == (3, 4)


def test_free_only_helium_lottery_and_reservation_headroom(store):
    ts = db.next_pt_midnight_ts(time.time()) - 1
    totals = with_account_tiers({HELIUM: matrix(50)}, [
        {"tier": "Free"}, {"tier": "Free", "session_expired": True},
        {"tier": "Free", "models": {HELIUM: {"eligible": False}}},
    ])
    store.save_matrix_snapshots(totals, now=ts, free_helium_lanes=3)
    pool = capacity(store, HELIUM, ts)
    assert pool["available_lanes"] == pool["time_cap"] == pool["physical_headroom"] == 3
    key = member(store, now=ts)["key_value"]
    opts = dict(now=ts, check_rpm=False, _budget=(1, 1))
    accepted = store.acquire_quota_slot(key, HELIUM, **opts)
    assert accepted.allowed
    store.release_quota_slot(accepted.reservation)
    store.save_matrix_snapshots({HELIUM: dict(totals[HELIUM], available_lanes=0)}, now=ts)
    assert capacity(store, HELIUM, ts)["available_lanes"] == 0
    assert store.acquire_quota_slot(key, HELIUM, **opts).error_type == "insufficient_headroom"


@pytest.mark.parametrize("exhausted", ["requests", "tokens"])
def test_partial_free_helium_exhaustion_limits_reservations(store, monkeypatch, exhausted):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "aistudio-api" / "src"))
    from aistudio_api.application import account_rotator as rot

    model = "gemini-helium"
    accounts = {str(i): SimpleNamespace(id=str(i), enabled=True, tier="Free", name=str(i), email="")
                for i in range(10)}
    rotator = rot.AccountRotator(SimpleNamespace(list_accounts=accounts.values, get_account=accounts.get))
    for i, aid in enumerate(accounts):
        stats = rot.AccountModelDailyStats()
        if i and exhausted == "requests":
            stats.requests = stats.success = 50
        elif i:
            stats.total_tokens = 10_000_000
        rotator._stats[aid] = rot.AccountStats(account_id=aid, daily_date_la=rot.get_pacific_date_key(),
                                               daily_models={model: stats})
    sample = rotator.get_quota_matrix([model])
    snap = sample["pool_totals"][model]
    assert (snap["eligible_accounts"], snap["available_accounts"], snap["available_lanes"]) == (10, 1, 3)
    assert snap["available_accounts_by_tier"]["free"] == 1
    assert sum(row["models"][model]["available"] for row in sample["accounts"]) == 1

    # Older rotators reported all healthy accounts even when the cells showed exhaustion.
    legacy = dict(snap, available_accounts=10)
    del legacy["available_lanes"], legacy["available_accounts_by_tier"]
    for row in sample["accounts"]:
        row["models"][model]["available"] = True
    ts = db.next_pt_midnight_ts(time.time()) - 31
    for source in (legacy, snap):
        totals = with_account_tiers({model: source}, sample["accounts"])
        store.save_matrix_snapshots(totals, now=ts, free_helium_lanes=3)
        pool = capacity(store, HELIUM, ts)
        assert (pool["available_accounts"], pool["available_lanes"]) == (1, 3)
        assert pool["time_cap"] == pool["physical_headroom"] == 4

    key = member(store, now=ts)["key_value"]
    opts = dict(check_rpm=False, _budget=(200_000, 65_536))
    first = store.acquire_quota_slot(key, HELIUM, now=ts, **opts)
    assert first.allowed and first.reservation.reserve_cost == 4
    store.release_quota_slot(first.reservation)
    assert capacity(store, HELIUM, ts + 1)["time_cap"] == 3
    denied = store.acquire_quota_slot(key, HELIUM, now=ts + 1, **opts)
    assert not denied.allowed and denied.error_type == "insufficient_headroom"


@pytest.mark.anyio
async def test_mixed_benefit_tiers_sync_as_three_capacity_tiers(store, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "aistudio-api" / "src"))
    from aistudio_api.application import account_rotator as rot

    monkeypatch.setattr(rot.settings, "persist_rotator", False)
    labels = ("Free", "Plus", "Pro", "Ultra", "Ultra_20X")
    accounts = {t: SimpleNamespace(id=t, enabled=True, tier=t, name=t, email="") for t in labels}
    rotator = rot.AccountRotator(SimpleNamespace(list_accounts=accounts.values, get_account=accounts.get))
    sample = rotator.get_quota_matrix()
    assert [row["tier"] for row in sample["accounts"]] == list(labels)
    expected = {
        HELIUM: ({"free": 2, "pro": 1, "ultra": 2}, 13),
        NEON: ({"free": 0, "pro": 1, "ultra": 2}, 7),
        CARBON: ({"free": 0, "pro": 0, "ultra": 2}, 2),
    }
    for bid, (counts, lanes) in expected.items():
        snap = sample["pool_totals"][bid.removeprefix("pg-")]
        assert snap["available_accounts_by_tier"] == counts
        assert snap["available_lanes"] == lanes

    # Also exercise the legacy sync path that derives lanes from the individual rows.
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=sample))) as client:
        app_for(client)
        for legacy in (False, True):
            if legacy:
                for snap in sample["pool_totals"].values():
                    del snap["available_lanes"], snap["available_accounts_by_tier"]
            synced = await store.refresh_upstream_matrix()
            for bid, (counts, lanes) in expected.items():
                snap = synced["pool_totals"][bid.removeprefix("pg-")]
                assert {t: snap["available_accounts_by_tier"].get(t, 0) for t in counts} == counts
                assert capacity(store, bid, time.time())["available_lanes"] == lanes


@pytest.mark.parametrize("tiers", [
    dict(available_accounts_by_tier={"Free": 2, "Pro": 1, "Ultra": 1}),
    dict(available_accounts_by_tier={"Plus": 1, "Trial": 1, "Pro": 1, "Ultra_20X": 1}),
    dict(available_free_accounts=2, available_pro_accounts=1, available_ultra_accounts=1),
])
def test_mixed_pool_free_lanes_only_for_helium(store, tiers):
    ts = db.next_pt_midnight_ts(time.time()) - 1
    snap = matrix(available_accounts=4, eligible_accounts=4, **tiers)
    store.save_matrix_snapshots({HELIUM: snap, NEON: snap, CARBON: snap}, now=ts,
                                shared_paid_non4c_lanes=5, free_helium_lanes=6)
    helium = capacity(store, HELIUM, ts)
    assert helium["available_lanes"] == helium["raw_headroom"] == 11
    # Six dedicated lanes and half of the five paid lanes, rounded down.
    assert helium["physical_headroom"] == 8 and capacity(store, NEON, ts)["physical_headroom"] == 2
    assert capacity(store, NEON, ts)["available_lanes"] == 5
    assert capacity(store, CARBON, ts)["available_lanes"] == 1


@pytest.mark.parametrize("bid,hard", [(CARBON, 120000), (NEON, 200000), (HELIUM, 200000)])
def test_input_hard_cap(store, bid, hard):
    key = member(store, bid)
    result = store.acquire_quota_slot(key["key_value"], bid, request_body=json.dumps(
        {"messages": [{"content": "中" * (hard + 1)}]}, ensure_ascii=False).encode())
    assert result.status_code == 400 and result.error_type == "context_too_large"


@pytest.mark.parametrize("protocol", ["openai", "gemini"])
@pytest.mark.parametrize("floor,limit", [
    (None, None), (None, 1), (None, 65_536),
    ("4096", 65_536), ("4096", "65536"), ("4096", 65_536.0),
])
def test_dispatch_floor_protects_one_ticket_and_physical_headroom(store, monkeypatch, protocol, floor, limit):
    if floor is None:
        monkeypatch.delenv("AISTUDIO_MAX_OUTPUT_TOKENS", raising=False)
    else:
        monkeypatch.setenv("AISTUDIO_MAX_OUTPUT_TOKENS", floor)
    ts = time.time()
    key = member(store, quota=1, now=ts)["key_value"]

    def admit(size):
        text = "中" * size
        if protocol == "openai":
            body = {"messages": [{"role": "user", "content": text}]}
            if limit is not None:
                body["max_tokens"] = limit
        else:
            body = {"contents": [{"role": "user", "parts": [{"text": text}]}]}
            if limit is not None:
                body["generationConfig"] = {"maxOutputTokens": limit}
        raw = json.dumps(body, ensure_ascii=False).encode()
        assert tokens.worst_total_tokens(*tokens.request_budget(raw, protocol)) == size * 5 // 4 + 65_536 + 8192
        return store.acquire_quota_slot(key, HELIUM, now=ts, protocol=protocol, request_body=raw, check_rpm=False)

    store.save_matrix_snapshots({HELIUM: matrix(10)}, now=ts)
    assert admit(24_000).error_type == "insufficient_grant_for_large_context"
    # 86,228 tokens fit one ticket but need two physical slots at this benchmark.
    store.save_matrix_snapshots({HELIUM: matrix(1, sliding_benchmark_tokens=80_000)}, now=ts)
    assert admit(10_000).error_type == "insufficient_headroom"
    with closing(store._connect()) as conn:
        assert not conn.execute("SELECT 1 FROM quota_grant_leases").fetchone()
        assert conn.execute("SELECT used_valid FROM quota_grants").fetchone()[0] == 0


@pytest.mark.parametrize("setting,requested,expected", [
    ("", 1, 65_536), ("invalid", 1, 65_536), (" 4096 ", 0, 4096), ("4096", 1, 4096),
    ("4096", 8192, 8192), ("99999", 1, 65_536), ("4096", 99999, 65_536),
    ("0", 1, 1), ("-1", 1, 1), ("0", 0, 65_536),
])
def test_output_floor_configuration(monkeypatch, setting, requested, expected):
    monkeypatch.setenv("AISTUDIO_MAX_OUTPUT_TOKENS", setting)
    assert tokens.worst_total_tokens(0, requested) == expected + 8192


@pytest.mark.parametrize("benchmark,budget", [(133333, (80000, 1)), (30000, (20000, 1))])
def test_atomic_slot_bound_both_directions_and_no_double_debit(store, benchmark, budget):
    ts = time.time()
    key = member(store, quota=5)
    opts = dict(now=ts, check_rpm=False)
    store.save_matrix_snapshots({HELIUM: matrix(1, sliding_benchmark_tokens=benchmark)}, now=ts)
    denied = store.acquire_quota_slot(key["key_value"], HELIUM, _budget=budget, **opts)
    assert not denied.allowed and denied.error_type == "insufficient_headroom"
    with closing(store._connect()) as conn:
        assert not conn.execute("SELECT 1 FROM quota_grant_leases").fetchone()
        assert conn.execute("SELECT used_valid FROM quota_grants").fetchone()[0] == 0
    store.save_matrix_snapshots({HELIUM: matrix(10, available_lanes=10)}, now=ts, shared_paid_non4c_lanes=10)
    accepted = store.acquire_quota_slot(key["key_value"], HELIUM, _budget=(1, 1), **opts)
    assert accepted.allowed
    store.save_matrix_snapshots({HELIUM: matrix(9, settled_effective_remaining=10, available_lanes=10)}, now=ts, shared_paid_non4c_lanes=10)
    pool = capacity(store, HELIUM, ts)
    assert pool["active_reserved_slots"] == 1 and pool["idle_unspent_grants"] == 4
    assert pool["physical_headroom"] == 5
    store.release_quota_slot(accepted.reservation)


def test_two_writers_compete_for_one_live_slot(store, tmp_path):
    ts = time.time()
    key = member(store)
    other = db.ZyStore(store.db_path, data_dir=tmp_path)
    store.save_matrix_snapshots({HELIUM: matrix(1, settled_effective_remaining=12)}, now=ts)

    def reserve(writer):
        return writer.acquire_quota_slot(key["key_value"], HELIUM, now=ts, check_rpm=False)

    with ThreadPoolExecutor(max_workers=2) as workers:
        decisions = list(workers.map(reserve, (store, other)))
    assert sorted(r.status_code for r in decisions) == [200, 429]
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM quota_grant_leases WHERE state='reserved'").fetchone()[0] == 1


@pytest.mark.anyio
async def test_expired_access_sweep_reverify_and_oauth_preserve_key_and_grant(store, monkeypatch):
    ts = time.time()
    key = member(store, now=ts)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET activated_until=?,code_strike_count=1 WHERE discord_id=?", (ts, DID))
        conn.execute("UPDATE api_keys SET total_used=42")
        conn.execute("UPDATE quota_grants SET used_valid=2,calls_valid=2")
        before = dict(conn.execute("SELECT * FROM quota_grants").fetchone())
    assert store.check_non_gen_key_access(key, now=ts)[:3] == (False, 401, "lease_expired")
    result = store.acquire_quota_slot(key["key_value"], HELIUM, now=ts)
    assert result.status_code == 401 and result.error_type == "lease_expired"
    assert not store.kick_delete(DID, reason="lease_expired")
    store.tick_lottery_and_audits(now=ts)
    rev = await discord_auth.reverify_discord_user(client=None, store=store, discord_id=DID, force=True)
    assert not rev.active and rev.reason_code == "lease_expired"
    cookie = discord_auth.issue_portal_session(DID)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(None)),
                                 base_url="http://local.test") as client:
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, cookie)
        response = await client.get("/api/portal/me")
        assert response.status_code == 401 and response.json()["reason"] == "lease_expired"
    store.set_settings({"discord_client_id": "test", "discord_client_secret": "test"})
    provider = SimpleNamespace(verify_membership=AsyncMock(return_value=SimpleNamespace(
        allowed=True, guild_id="guild", roles=[], tier_id="default")))
    monkeypatch.setattr(discord_auth, "get_guild_auth_provider", lambda _: provider)

    def discord(req):
        if req.method == "POST":
            return httpx.Response(200, json={"access_token": "test-token", "refresh_token": "test-refresh"})
        return httpx.Response(200, json={"id": DID, "username": "renewed"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(discord)) as client:
        renewed = await discord_auth.complete_discord_oauth_detailed(
            client=client, store=store, code="test-code", redirect_uri="http://local.test/callback")
    assert renewed.ok and renewed.user["code_strike_count"] == 1
    assert renewed.user["activated_until"] == renewed.user["activated_at"] + 7 * 86400
    assert renewed.key_row["key_value"] == key["key_value"] and renewed.key_row["total_used"] == 42
    assert store.check_non_gen_key_access(renewed.key_row)[0]
    with closing(store._connect()) as conn:
        assert dict(conn.execute("SELECT * FROM quota_grants").fetchone()) == before


def test_relogin_does_not_revive_disabled_keys_or_banned_accounts(store):
    key = member(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE api_keys SET enabled=0")
        conn.execute("UPDATE discord_users SET activated_until=1")
    _, renewed = store.issue_or_get_discord_key(discord_id=DID, username="again")
    assert renewed["key_value"] == key["key_value"]
    assert store.check_non_gen_key_access(renewed)[1:3] == (403, "key_disabled")
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET is_banned=1")
    with pytest.raises(ValueError, match="account_banned"):
        store.issue_or_get_discord_key(discord_id=DID, username="again")


def test_revoked_membership_still_releases_grant(store):
    key = member(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET guild_status='revoked',activated_until=1")
    assert store.check_non_gen_key_access(key)[1:3] == (401, "guild_revoked")
    assert store.get_key_by_value(key["key_value"]) is None and not store.get_discord_user(DID)
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT status FROM quota_grants").fetchone()[0] == "released"


def test_physical_usage_separate_from_failed_request_billing(store):
    store.record_log(key_id="k", key_name="test", model=HELIUM, status_code=502, duration_ms=30,
                     upstream_total_tokens=1234, upstream_retries=2, billed_tickets=0)
    record = store.query_logs()[0]
    assert (record["upstream_total_tokens"], record["upstream_retries"], record["billed_tickets"]) == (1234, 2, 0)


def test_newer_ledger_clock_skips_replayed_days(store):
    member(store)
    due = 1_800_000_000
    with closing(store._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE discord_users SET penalty_stacks=3,last_violation_at=?", (due - 72 * 3600,))
        conn.execute("UPDATE user_standing_ledger SET penalty_stacks=3,last_decay_at=?", (due + 86400,))
        store._decay_locked(conn, due + 2 * 86400)
        assert [r[0] for r in conn.execute("SELECT created_at FROM penalty_events")] == [due + 2 * 86400]
        assert conn.execute("SELECT penalty_stacks FROM discord_users").fetchone()[0] == 2


@pytest.mark.anyio
async def test_matrix_refresh_counts_only_available_model_lanes(store):
    def upstream(req):
        assert req.url.path == "/rotation/matrix"
        return httpx.Response(200, json={
            "pool_totals": {NEON: matrix(available_accounts=2), HELIUM: matrix(available_lanes=0)},
            "accounts": [{"tier": "Ultra"}, {"tier": "Pro"},
                         {"tier": "Pro", "models": {NEON: {"available": False}}},
                         {"tier": "Ultra", "enabled": False}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        app_for(client)
        assert await store.refresh_upstream_matrix()
    assert capacity(store, NEON, time.time())["available_lanes"] == 5
    assert capacity(store, HELIUM, time.time())["physical_headroom"] == 0


def test_last_minute_time_bound_and_admin_bypass(store):
    ts = db.next_pt_midnight_ts(time.time()) - 1
    key = member(store, now=ts)
    store.save_matrix_snapshots({HELIUM: matrix(100, available_lanes=1)}, now=ts)
    result = store.acquire_quota_slot(key["key_value"], HELIUM, now=ts, _budget=(80000, 1))
    assert result.error_type == "insufficient_headroom"
    store.set_settings({"admin_discord_id": DID})
    admin = store.acquire_quota_slot(key["key_value"], HELIUM, now=ts, _budget=(80000, 1))
    assert admin.allowed and admin.reservation.reserve_cost == 0
    store.release_quota_slot(admin.reservation)


@pytest.mark.parametrize("protocol,body,expected", [
    ("openai", {"max_completion_tokens": 10, "max_tokens": 100}, 10),
    ("openai", {"max_completion_tokens": None, "max_tokens": 100}, 100),
    ("openai", {"max_tokens": 11}, 11),
    ("openai", {"max_output_tokens": 1, "generationConfig": {"maxOutputTokens": 1}}, 65_536),
    ("openai", {"max_completion_tokens": "1", "max_tokens": 2}, 65_536),
    ("gemini", {"generationConfig": {"maxOutputTokens": 12}}, 12),
    ("gemini", {"generation_config": {"max_output_tokens": 13}}, 13),
    ("gemini", {"max_tokens": 1, "max_completion_tokens": 1}, 65_536),
    *(("gemini", {"generationConfig": value, "generation_config": {"max_output_tokens": 1}}, 65_536)
      for value in (True, False, "1", 1.0, 0, -1, None)),
])
def test_protocol_output_limits_without_floor(monkeypatch, protocol, body, expected):
    monkeypatch.setenv("AISTUDIO_MAX_OUTPUT_TOKENS", "0")
    assert tokens.worst_total_tokens(*tokens.request_budget(body, protocol)) == expected + 8192


@pytest.mark.parametrize("aliases", [
    {"generationConfig": {"max_output_tokens": 17}},
    {"generation_config": {"maxOutputTokens": 19}},
    {"generation_config": {"max_output_tokens": 1}, "generationConfig": {"max_output_tokens": 23}},
    {"generation_config": {"max_output_tokens": 1, "maxOutputTokens": 29}},
    {"generationConfig": {"maxOutputTokens": None, "max_output_tokens": 1}},
    {"generationConfig": {}, "generation_config": {"max_output_tokens": 1}},
    {"generationConfig": None, "generation_config": {"max_output_tokens": 1}},
])
def test_gemini_alias_precedence_matches_schema(monkeypatch, aliases):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "aistudio-api" / "src"))
    from aistudio_api.api.schemas import GeminiGenerateContentRequest

    monkeypatch.setenv("AISTUDIO_MAX_OUTPUT_TOKENS", "0")
    body = {"contents": [], **aliases}
    config = GeminiGenerateContentRequest.model_validate(body).generationConfig
    limit = config.maxOutputTokens if config is not None else None
    budget = tokens.request_budget(body, "gemini")
    assert budget == (0, limit or 0)
    assert tokens.worst_total_tokens(*budget) == (limit or 65_536) + 8192


@pytest.mark.parametrize("floor,expected", [("0", 65_536), ("4096", 4096)])
def test_missing_or_null_output_limits_use_floor(monkeypatch, floor, expected):
    monkeypatch.setenv("AISTUDIO_MAX_OUTPUT_TOKENS", floor)
    for protocol, body in (
        ("openai", {}),
        ("openai", {"max_tokens": None}),
        ("openai", {"max_completion_tokens": None}),
        ("gemini", {}),
        ("gemini", {"generationConfig": {"maxOutputTokens": None, "max_output_tokens": 1}}),
        ("gemini", {"generation_config": {"max_output_tokens": None}}),
    ):
        budget = tokens.request_budget(body, protocol)
        assert budget == (0, 0)
        assert tokens.worst_total_tokens(*budget) == expected + 8192


@pytest.mark.parametrize("value", [True, False, "1", 1.0, 0, -1, ""])
def test_invalid_output_limits_reserve_full_ceiling(monkeypatch, value):
    monkeypatch.setenv("AISTUDIO_MAX_OUTPUT_TOKENS", "4096")
    for protocol, body in (
        ("openai", {"max_tokens": value}),
        ("openai", {"max_completion_tokens": value}),
        ("openai", {"max_completion_tokens": value, "max_tokens": 1}),
        ("gemini", {"generationConfig": {"maxOutputTokens": value}}),
        ("gemini", {"generation_config": {"max_output_tokens": value}}),
        ("gemini", {"generation_config": {"maxOutputTokens": value, "max_output_tokens": 1}}),
    ):
        budget = tokens.request_budget(body, protocol)
        assert budget == (0, 65_536)
        assert tokens.worst_total_tokens(*budget) == 65_536 + 8192


def test_standalone_tick_prunes_transient_tombstones_and_preserves_unsharded_totals(tmp_path):
    solo = db.ZyStore(tmp_path / "solo.db", data_dir=tmp_path)
    now = time.time()
    old = now - 32 * 86400
    with closing(solo._connect()) as conn, conn:
        solo.peer.tombstone(conn, "observed_ua", "old", old, persist=True)
        solo.peer.tombstone(conn, "admin_passkey", "old", old)
        conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status,audit_status,used_valid,calls_valid,junk_strikes)
            VALUES (?,1,'42','pg-gemini-4-carbon',8,'expired','done',4,3,2)""", (db.pt_date_key(old),))
    asyncio.run(solo.peer.tick(now=now))
    with closing(solo._connect()) as conn:
        assert {tuple(r) for r in conn.execute("SELECT entity_type,entity_key FROM peer_tombstones")} == {
            ("admin_passkey", "old"), ("retired_vps_node", "azure-hk")}
        assert tuple(conn.execute("SELECT used_valid,calls_valid,junk_strikes FROM quota_grants").fetchone()) == (4, 3, 2)


def test_arena_draw_shortcuts_and_repeatability():
    from gateway.zy.lottery_engine import estimate_bucket_win_probabilities, simulate_single_candidate_prob

    apps = [{"discord_id": str(i), "requested_quota": q, "weight": 1} for i, q in enumerate([0, 2, 3, 7])]
    assert estimate_bucket_win_probabilities(0, apps) == dict.fromkeys("0123", 0.0)
    assert estimate_bucket_win_probabilities(5, apps) == {"0": 0, "1": 100, "2": 100, "3": 0}
    result = estimate_bucket_win_probabilities(4, apps)
    assert estimate_bucket_win_probabilities(4, apps) == result
    assert result["1"] + result["2"] == 100 and 35 < result["2"] < 65
    assert simulate_single_candidate_prob(4, apps, viewer_did="2", sim_quota=2, sim_weight=1) == 100
    assert apps[2]["requested_quota"] == 3


def test_arena_roster_simulation_feed_and_titles(store, monkeypatch):
    now = db.next_pt_midnight_ts(time.time()) + 300
    monkeypatch.setattr(time, "time", lambda: now)
    first, other = "112345678901234567", "212345678901234568"
    _, key = store.issue_or_get_discord_key(discord_id=first, username="Alice", avatar="a"*32)
    store.issue_or_get_discord_key(discord_id=other, username="Bob", global_name="群友乙")
    bid, second = [r["id"] for r in store.list_buckets() if r["enabled"]][:2]
    for name in (bid, second):
        store.upsert_bucket(name, min_claim=1, max_claim=20)
    store.set_settings({"lottery_window_times_bjt": time_utils.bjt_now(now-300).strftime("%H:%M")})
    allow_tw_egress(store)
    sample_capacity(store, now, carbon=10, neon=10, helium=10)
    store.tick_lottery_and_audits(now=now)
    with closing(store._connect()) as conn, conn:
        conn.execute("""UPDATE lottery_windows SET manual_override=1,status='pending',start_ts=?,end_ts=?
            WHERE pt_date=? AND window_idx=1""", (now-60, now+600, time_utils.bjt_date_key(now)))
        for idx in range(1, 4):
            conn.execute("""INSERT INTO lottery_windows
                (pt_date,window_idx,status,start_ts,end_ts,settled_at,server_seed,seed_hash,summary_json)
                VALUES('2020-01-01',?,'settled',1,2,?,'secret','hash',?)""",
                (idx, idx+2, json.dumps({bid: {"pool_available": 10}})))
            for did, outcome, weight, grant in ((first, "won", 0.0001, 10), (other, "lost", 1, 0)):
                conn.execute("""INSERT INTO lottery_applications
                    (pt_date,window_idx,discord_id,bucket_id,requested_quota,status,final_weight,granted_quota)
                    VALUES('2020-01-01',?,?,?,10,?,?,?)""", (idx, did, bid, outcome, weight, grant))
    portal = TestClient(gw.app, base_url="https://charity.example.org")
    endpoint = "/api/portal/lottery/arena"
    assert portal.get(endpoint).status_code == 401
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session(first))
    store.submit_or_update_lottery_application(first, bid, 8)
    data = portal.get(endpoint).json()
    assert data["window_open"] and data["my_state"]["win_prob_pct"] == 100
    store.submit_or_update_lottery_application(other, bid, 8)
    resp = portal.get(endpoint, params={"sim_bucket": bid, "sim_quota": 2})
    data = resp.json()
    assert 35 < data["my_state"]["win_prob_pct"] < 65
    assert data["simulation"]["win_prob_pct"] == 100
    pool = next(p for p in data["pools"] if p["id"] == bid)
    assert pool["applicants_count"] == 2 and pool["requested_sum"] == 16
    assert {"live_feed", "events", "latest_settlement", "leaderboards"}.isdisjoint(data)
    assert "applicants" not in pool
    band = data["peer_band"]
    assert band["active"] and band["bucket_id"] == bid and not band["hidden_by_crowd"]
    rival, = band["rivals"]
    assert rival["display_name"] == "群友乙" and "discord_id" not in rival
    assert abs(rival["win_probability"] - band["my_win_probability"]) <= 10.0
    assert all(value not in resp.text for value in (first, other, "discord_id", key["key_value"], "sk-egg-"))
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session(other))
    image = portal.get(endpoint).json()["peer_band"]["rivals"][0]["avatar_url"]
    assert image.startswith(endpoint+"/avatar/")
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session(first))
    async def serve_image(request):
        assert request.url.host == "cdn.discordapp.com" and first in request.url.path
        return httpx.Response(200, content=b"image", headers={"Content-Type": "image/png"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(serve_image))
    monkeypatch.setattr(gw, "_client", client)
    assert portal.get(image).content == b"image"
    asyncio.run(client.aclose())
    monkeypatch.setattr(gw, "_client", None)
    store.submit_or_update_lottery_application(other, second, 7)
    assert portal.get(endpoint).json()["peer_band"]["rivals"] == []
    store.cancel_lottery_application(other)
    assert portal.get(endpoint).json()["my_state"]["win_prob_pct"] == 100
    for i in range(26):
        did = str(50000 + i)
        store.issue_or_get_discord_key(discord_id=did, username=f"peer{i}")
        store.submit_or_update_lottery_application(did, bid, 8)
    band = portal.get(endpoint).json()["peer_band"]
    assert band["total_in_band"] > 25 and band["hidden_by_crowd"] is True and band["rivals"] == []
    store.grant_direct_ticket(first, bid, 8, window_idx=1)
    notice = portal.get("/api/portal/lottery").json()["my_status"]["latest_win_notice"]
    assert notice["bucket_id"] == bid and notice["granted_quota"] == 8
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session(other))
    assert portal.get("/api/portal/lottery").json()["my_status"]["latest_win_notice"] is None


def test_primary_roles_and_keys_filters(store):
    c = admin()
    roles = [dict(role_id=str(i), name=f"role{i}", priority=i, access="cosmetic") for i in (1, 2)]
    path = ROOT+"primary-roles"
    assert c.put(path, json={"roles": roles[::-1]}).json()["roles"] == roles
    assert c.get(path).json()["roles"] == roles
    for did, name, ids in (("101", "Alice", ["99", "2", "1"]), ("102", "Bob", ["2"]), ("103", "Carol", ["99"])):
        store.issue_or_get_discord_key(discord_id=did, username=name, roles=ids)
    store.update_discord_user("102", {"penalty_stacks": 1})
    store.update_discord_user("103", {"is_banned": True})

    def users(**params):
        rows = c.get(ROOT+"keys-overview", params=params).json()["discord_users"]
        return {u["discord_id"]: u["primary_role"] for u in rows}

    assert users() == {"101": {"role_id": "1", "name": "role1"},
                       "102": {"role_id": "2", "name": "role2"}, "103": None}
    assert set(users(role_id="2")) == {"101", "102"} and set(users(role_id="99")) == {"101", "103"}
    assert set(users(state="risk")) == {"102"}
    assert set(users(state="banned")) == {"103"}
    assert set(users(q="LIC")) == {"101"}
    assert set(users(state="normal", role_id="1", q="101")) == {"101"}
    assert not users(state="risk", role_id="1", q="Alice")

    roles[0]["access"] = "whitelist"
    assert c.put(path, json={"roles": roles}).status_code == 200
    store.set_settings({"admin_discord_id": "102"})
    store.issue_or_get_discord_key(discord_id="104", username="NoRole", roles=[])
    assert set(users()) == {"101", "102", "103", "104"}
    assert set(users(role_id="1")) == {"101"}
    assert set(users(role_id="99")) == {"101", "103"}


def test_round4_admin_accounts_matrix_tier_reference_and_retired_endpoints(store, monkeypatch):
    def upstream_handler(req):
        p = req.url.path
        if p == "/api/accounts":
            return httpx.Response(200, json=[
                {"id": "acc_1", "name": "Pro1", "email": "p1@g.co", "tier": "Pro", "enabled": True},
                {"id": "acc_2", "name": "Ultra1", "email": "u1@g.co", "tier": "Ultra", "enabled": True},
                {"id": "acc_3", "name": "Exp1", "email": "e1@g.co", "tier": "Pro", "enabled": True},
            ])
        if p == "/rotation":
            return httpx.Response(200, json={"accounts": {
                "acc_1": {"session_expired": False, "today_total_requests": 3, "today_total_tokens": 1200, "cooldown_remaining": 0},
                "acc_2": {"session_expired": False, "today_total_requests": 1, "today_total_tokens": 500, "cooldown_remaining": 45},
                "acc_3": {"session_expired": True, "today_total_requests": 0, "today_total_tokens": 0, "cooldown_remaining": 0},
            }})
        if p == "/rotation/matrix":
            return httpx.Response(200, json={
                "strategy": "quota_balanced",
                "models": ["gemini-4-neon"],
                "model_labels": {"gemini-4-neon": "pg-gemini-4-neon"},
                "pool_totals": {"gemini-4-neon": {"used": 4, "limit": 200, "remaining": 196, "tokens_used": 1700, "token_limit": 45000000}},
                "accounts": [
                    {"account_id": "acc_1", "tier": "Pro", "enabled": True},
                    {"account_id": "acc_2", "tier": "Ultra_20X", "enabled": True},
                    {"account_id": "acc_3", "tier": "Pro", "enabled": False},
                ],
            })
        if p == "/v1beta/models":
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-4-neon"},
                {"name": "models/gemma-4-31b-it"},
            ]})
        return httpx.Response(200, json={"ok": True})

    uclient = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    monkeypatch.setattr(gw, "_client", uclient)
    c = admin()
    try:
        r_acc = c.get(ROOT + "accounts")
        assert r_acc.status_code == 200
        d_acc = r_acc.json()
        assert d_acc["matrix"]["strategy"] == "quota_balanced"
        states = {a["id"]: a["health_state"] for a in d_acc["accounts"]}
        assert states == {"acc_1": "healthy", "acc_2": "cooldown", "acc_3": "session_expired"}

        r_tr = c.get(ROOT + "tier-reference?refresh=true")
        assert r_tr.status_code == 200
        d_tr = r_tr.json()
        assert d_tr["account_tier_counts"] == {"Ultra": 1, "Pro": 1, "Free": 0}
        by_id = {r["model_id"]: r for r in d_tr["reference_rows"]}
        assert by_id["pg-gemini-4-neon"]["tiers"]["Free"]["available"] is False
        assert by_id["pg-gemini-4-neon"]["tiers"]["Pro"]["available"] is True
        assert "pg-gemma-4-31b-it" not in by_id
        assert len(by_id) == 3
        with closing(store._connect()) as conn:
            assert not conn.execute("SELECT 1 FROM matrix_snapshots").fetchone()
        assert c.get(ROOT + "extension/download").status_code == 410
        assert c.get(ROOT + "weblogin/status").status_code == 410
        assert c.post(ROOT + "weblogin/start").status_code == 410
    finally:
        asyncio.run(uclient.aclose())


def test_v23_member_panel_grants_and_appeals(store):
    sample_capacity(store)
    first, second = "123456789012345678", "223456789012345678"
    for did in (first, second):
        store.issue_or_get_discord_key(discord_id=did, username="same", global_name="12345", roles=["1", "2"])
    client = admin()
    ref = member_token(first)
    grant = dict(target="@same", bucket_id="4C", quota=10)
    for target in ("@same", "SAME"):
        error = client.post(ROOT+"lottery/grant-direct", json=dict(grant, target=target))
        assert error.status_code == 400 and "同名冲突" in error.json()["detail"]
        assert "member_ref" in error.text and "18 位数字 ID" in error.text
        assert_private(error.json())
    result = client.post(ROOT+"lottery/grant-direct", json=dict(grant, target=first))
    assert result.status_code == 200 and result.json()["display_name"] == "12345"
    assert_private(result.json())
    gid = result.json()["grant"]["id"]
    for q in ("12345", "@same", "SAME", first):
        data = client.get(ROOT+"keys-overview", params=dict(q=q, role_id="2", ticket_filter="active_ticket")).json()
        assert data["counts"]["total_all"] == data["pagination"]["filtered_total"] == 1
        user = data["items"][0]
        assert user["member_ref"] == user["sub_label"] == user["handle"] == "@same"
        assert_private(data)
    for q in ("12345", "@same", "SAME", first, ref):
        items = client.get(ROOT+"lottery/items", params=dict(q=q, source="manual")).json()
        assert items["pagination"]["total"] == 1 and items["items"][0]["id"] == gid
        assert_private(items)
    for action in ("revoke_grants", "compensate_direct"):
        result = client.post(ROOT+"lottery/batch", json=dict(action=action, ids=[gid, gid], quota=7)).json()
        assert (result["succeeded"], result["skipped"]) == (1, 1)
    result = client.post(ROOT+"discord-users/batch", json=dict(targets=[ref], action="add_debuff", reason="test reason"))
    assert result.json()["succeeded"] == 1
    assert_private(result.json())
    assert store.standing_notice(first)["events"][0]["title"] == "test reason"
    penalties = client.get(ROOT+"security/penalties", params={"filter": "has_debuff", "q": ref}).json()
    assert penalties["items"][0]["member_ref"] == "@same"
    assert_private(penalties)
    appeal = store.submit_penalty_appeal(first, "please review this")
    data = client.get(ROOT+"appeals", params=dict(q=ref, appeal_type="penalty")).json()
    assert data["pagination"]["total"] == 1
    assert_private(data)
    batch = dict(appeal_ids=[appeal["appeal_id"]]*2, decision="approve", admin_note="verified")
    result = client.post(ROOT+"appeals/batch", json=batch).json()
    assert result["succeeded"] == result["skipped"] == 1
    assert store.get_standing(first)["penalty_stacks"] == 0


def test_compensation_expiry_order_and_sweep(store):
    did, bid, ts = "246813579123456789", "pg-gemini-4-carbon", time.time()
    store.issue_or_get_discord_key(discord_id=did, username="tester")
    sample_capacity(store, ts)
    manual = store.grant_direct_ticket(did, bid, 2, now=ts, duration_minutes=60)
    expiry = db.next_pt_midnight_ts(ts) + 60
    for idx in (-1, -2):
        store.grant_direct_ticket(did, bid, 1, window_idx=idx, now=ts, expires_at=expiry)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET expires_at=0 WHERE id=?", (manual["id"],))
        active = store.active_grants(conn, ts, did)
        assert [row["window_idx"] for row in active] == [0, -1, -2]
        assert store.release_preview(active[1], ts+10801)["is_exempt"]
    store.tick_lottery_and_audits(now=expiry)
    with closing(store._connect()) as conn:
        assert [tuple(r) for r in conn.execute("""SELECT status,audit_status,updated_at FROM quota_grants
            WHERE window_idx<0""")] == [("expired", "exempt_manual", expiry)] * 2
        assert not conn.execute("SELECT 1 FROM penalty_events").fetchone()


@pytest.mark.parametrize("elapsed,used,allowed", [(10800, 0, True), (10801, 3, False), (10801, 4, True)])
def test_v23_release_boundaries(store, elapsed, used, allowed):
    did, ts = "246813579123456789", 1715300000.0
    store.issue_or_get_discord_key(discord_id=did, username="test")
    sample_capacity(store, ts)
    grant = store.grant_direct_ticket(did, "4C", 20, window_idx=1, now=ts, duration_minutes=300)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET used_valid=? WHERE id=?", (used, grant["id"]))
        row = conn.execute("SELECT * FROM quota_grants WHERE id=?", (grant["id"],)).fetchone()
    target = dict(grant_id=row["id"], grant_gen=row["grant_gen"])
    preview = store.release_preview(row, ts + elapsed)
    assert preview["can_release"] == preview["is_exempt"] == allowed
    if not allowed:
        with pytest.raises(ValueError, match="20%"):
            store.release_active_grant(did, now=ts+elapsed, **target)
        return
    store.release_active_grant(did, now=ts+elapsed, **target)
    with closing(store._connect()) as conn:
        saved = conn.execute("SELECT * FROM quota_grants WHERE id=?", (grant["id"],)).fetchone()
        assert saved["audit_status"] == "exempt_returned"
        assert saved["returned_eligible"] == 20-used


def test_v23_18_digit_config_whitelist_and_avatar_proxy(store):
    c = admin()
    role_18 = "100000000000000001"
    did_18 = "200000000000000002"
    avatar_hash = "c" * 32
    roles = [dict(role_id=role_18, name="SuperVIP", priority=1, access="cosmetic")]
    c.put(ROOT + "primary-roles", json={"roles": roles})
    assert c.get(ROOT + "primary-roles").json()["roles"][0]["role_id"] == role_18
    _, key = store.issue_or_get_discord_key(discord_id=did_18, username="real_vip", avatar=avatar_hash, roles=[role_18])
    overview = c.get(ROOT + "keys-overview", params={"role_id": role_18}).json()
    assert overview["primary_roles"][0]["role_id"] == role_18
    assert overview["pagination"]["filtered_total"] == 1
    assert did_18 not in str(overview) and "#u_" not in str(overview)
    store.record_log(key_id=key["key_id"], discord_id=did_18, model="carbon", duration_ms=10, status_code=200, key_name="vip_key")
    logs = c.get(ROOT + "logs", params={"limit": 10}).json()
    assert_private(logs)
    assert "cdn.discordapp.com" not in str(logs)
    target = next(item for item in logs["items"] if item["member_ref"] == "@real_vip")
    assert target["handle"] == target["sub_label"] == "@real_vip"
    assert target["display_name"] == "real_vip"
    assert target["avatar_url"] == f"/__zy/admin/avatar/{avatar_hash}"
    assert c.get(target["avatar_url"]).status_code == 404
