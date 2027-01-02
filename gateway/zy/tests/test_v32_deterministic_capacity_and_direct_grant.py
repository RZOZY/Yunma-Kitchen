"""Offline regression tests for V3.2 matrix accounting and manual admission."""
import asyncio
import contextlib
import json
import time
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from gateway._gw import proxy_keepalive
from gateway.zy import db
from gateway.zy._db import panels
from gateway.zy._db.capacity import CARBON, HELIUM, NEON


TS = 1_800_000_000.0
DAY = db.pt_date_key(TS)
END = db.next_pt_midnight_ts(TS)
DID = "123456789012345678"
OTHER = "234567890123456789"
REJECT = "当前模型可用物理余量不足，拒绝超额直发"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_NODE_ID", "yunmao-aws-jp")
    monkeypatch.setattr(time, "time", lambda: TS)
    result = db.ZyStore(tmp_path / "capacity.db", data_dir=tmp_path)
    with closing(result._connect()) as conn, conn:
        conn.executemany("""INSERT INTO discord_users(discord_id,guild_status,activated_until)
            VALUES(?,'active',?)""", [(did, END + 86400) for did in (DID, OTHER)])
    return result


def model(n=100, lanes=3, **extra):
    return {**dict(limit=1000, effective_remaining=n, remaining=n, settled_effective_remaining=n,
                   available_accounts=2, available_lanes=lanes), **extra}


def capacity(store, bid=CARBON, now=TS, **kwargs):
    with closing(store._connect()) as conn:
        return store.pool_capacity(conn, bid, now, **kwargs)


def attempt(store, seq, lid, slots, *, day=DAY, node="local", bid=CARBON):
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO upstream_attempt_events
            (origin_node,node_seq,pt_date,bucket_id,slots_bound,updated_at,lease_id)
            VALUES(?,?,?,?,?,?,?)""", (node, seq, day, bid, slots, TS, lid))


def lease(store, lid, slots, *, bid=CARBON, natural="", created=TS-1, state="reserved"):
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grant_leases
            (lease_id,natural_key,bucket_id,grant_gen,write_epoch,origin_node,origin_boot_seq,
             is_admin_lease,cost,reserve_cost,est_slots_bound,created_at,updated_at,state,pt_date,unit_tokens)
            VALUES(?,?,?,1,0,'local',1,?,?,?,?,?,?,?,?,80000)""",
            (lid, natural, bid, int(not natural), slots, slots, slots, created, created, state, DAY))


def grant(store, bid, quota, *, idx=0, did=DID, status="active"):
    with closing(store._connect()) as conn, conn:
        return conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status,expires_at)
            VALUES(?,?,?,?,?,?,?)""", (DAY, idx, did, bid, quota, status, END)).lastrowid


def test_lease_ownership_before_during_and_after_refresh(store):
    attempt(store, 1, "prior", 90)
    pre = store.attempt_watermarks()
    attempt(store, 2, "in-snapshot", 11)
    attempt(store, 3, "not-in-snapshot", 2)
    attempt(store, 4, "", 20)
    store.save_matrix_snapshots({CARBON: model()}, watermarks=pre,
                                settled_lease_ids=["in-snapshot", "late-settled"])
    assert capacity(store)["delta_slots"] == 2
    attempt(store, 5, "late-settled", 30)
    attempt(store, 6, "late-unsettled", 3)
    attempt(store, 7, "", 4)
    attempt(store, 8, "other-day", 60, day="2000-01-01")
    attempt(store, 9, "other-bucket", 70, bid=NEON)
    attempt(store, 1, "", 5, node="new")
    cap = capacity(store)
    assert cap["delta_slots"] == 2 + 3 + 4 + 5
    assert cap["u_snap"] == 100
    assert cap["u_net"] == cap["gross_slots"] == cap["physical_headroom"] == 86
    attempt(store, 10, "big", 200)
    assert capacity(store)["u_net"] == 0


def test_settled_but_locally_reserved_still_freezes_ticket(store):
    gid = grant(store, CARBON, 8)
    key = f"{DAY}|0|{DID}|{CARBON}"
    lease(store, "engine-done", 1, natural=key)
    lease(store, "unsettled", 3)
    lease(store, "new", 2, created=TS+1)
    snap = model(50, remaining=47, settled_effective_remaining=100)
    store.save_matrix_snapshots({CARBON: snap}, settled_lease_ids=["engine-done"])
    with closing(store._connect()) as conn:
        supply = store._physical_supply(conn, CARBON, TS+2)
        assert supply.snapshot["_sampled_slots"] == 3
        assert store._get_gen_inflight_cost_locked(conn, gid, key, 1) == 1
    cap = capacity(store, now=TS+2)
    assert cap["active_reserved_slots"] == 5
    assert cap["manual_active_included"] == cap["idle_tickets"] == cap["idle_slots"] == 7
    assert cap["u_snap"] == 50
    assert cap["headroom"] == 50 - 5 - 7
    store.settle_lease("engine-done", "committed", forwarded=True, total_tokens=1000)
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT lease_id FROM upstream_attempt_events").fetchone()[0] == "engine-done"
        assert store._get_gen_inflight_cost_locked(conn, gid, key, 1) == 0
    after = capacity(store, now=TS+2)
    assert after["delta_slots"] == 0
    assert after["headroom"] == cap["headroom"]
    store.settle_lease("unsettled", "released", forwarded=True)
    assert capacity(store, now=TS+2)["delta_slots"] == 3


@pytest.mark.parametrize("age,fresh", [(-0.01, False), (0, True), (6, True), (300, True), (300.01, False)])
def test_freshness_and_retired_controls(store, age, fresh):
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE model_buckets SET daily_pool_override=1 WHERE id=?", (CARBON,))
        conn.execute("INSERT OR REPLACE INTO system_settings VALUES('lottery_pool_safety_ratio','0.2',?)", (TS,))
    bucket = store.upsert_bucket(CARBON, daily_pool_override=0)
    assert "daily_pool_override" not in bucket
    assert store.resolve_bucket_daily_pool(dict(bucket, daily_pool_override=1),
                                           caps_map={CARBON: 100}, safety_ratio=0.01) == 100
    store.save_matrix_snapshots({CARBON: model(120, settled_effective_remaining=100)})
    cap = capacity(store, now=TS+age, safety_ratio=0.1)
    assert cap["sampled_at"] == TS
    assert cap["snapshot_age_sec"] == pytest.approx(age)
    assert cap["snapshot_stale"] is not fresh
    assert cap["headroom"] == (100 if fresh else 0)
    assert cap["block_reason"] == ("" if fresh else "snapshot_unavailable")


def test_pt_reset_and_time_caps(store):
    store.save_matrix_snapshots({CARBON: model(lanes=2), NEON: model(lanes=2), HELIUM: model(lanes=0)},
                                now=END-91, shared_paid_non4c_lanes=2, free_helium_lanes=0)
    assert capacity(store, now=END-91)["time_cap"] == 3
    assert capacity(store, NEON, END-91)["time_cap"] == 7
    assert capacity(store, HELIUM, END-91)["time_cap"] == 0
    assert capacity(store, now=END-1)["time_cap"] == 2
    assert capacity(store, now=END)["block_reason"] == "snapshot_unavailable"
    assert capacity(store, now=END)["headroom"] == 0


def test_manual_tickets_are_a_subset_before_benchmark_conversion(store):
    store.save_matrix_snapshots({CARBON: model(20, sliding_benchmark_tokens=40000)})
    grant(store, CARBON, 3)
    grant(store, CARBON, 2, idx=1, did=OTHER)
    cap = capacity(store)
    assert (cap["manual_active_included"], cap["idle_tickets"], cap["idle_slots"]) == (3, 5, 10)
    assert cap["raw_headroom"] == cap["physical_headroom"] == 10
    assert capacity(store, draw_ts=END)["idle_slots"] == 0


def test_snapshot_publication_is_atomic(store):
    store.save_matrix_snapshots({CARBON: model(10), NEON: model(10)}, shared_paid_non4c_lanes=2)
    with pytest.raises(TypeError):
        store.save_matrix_snapshots({CARBON: model(50), NEON: model(50, malformed=object())},
                                    shared_paid_non4c_lanes=9)
    assert capacity(store)["headroom"] == 10
    assert capacity(store, NEON)["shared_paid_non4c_lanes"] == 2


@pytest.mark.parametrize("h_idle,h_active,free_net,paid_net,n_result,h_result", [
    (1, 1, 2, 9, 4, 6),   # paid demands 9 and 8, floor both shares
    (4, 2, 0, 7, 4, 2),   # two Helium commitments overflow to paid lanes
    (12, 2, 0, 0, 0, 0),
])
def test_shared_paid_lanes_free_first_and_floor(store, h_idle, h_active, free_net, paid_net, n_result, h_result):
    now = END-60
    grant(store, NEON, 1)
    grant(store, HELIUM, h_idle)
    lease(store, "n-flight", 2, bid=NEON)
    lease(store, "h-flight", h_active, bid=HELIUM)
    store.save_matrix_snapshots({NEON: model(13, lanes=6), HELIUM: model(12, lanes=8)}, now=now,
                                shared_paid_non4c_lanes=6, free_helium_lanes=2)
    n, h = [capacity(store, bid, now) for bid in (NEON, HELIUM)]
    assert n["raw_headroom"] == 9
    assert h["raw_headroom"] == max(0, 12 - h_idle - h_active)
    for cap in (n, h):
        assert cap["shared_cap_applied"]
        assert cap["shared_paid_non4c_lanes"] == 6
        assert cap["paid_shared_time_cap"] == 12
        assert cap["free_helium_time_cap"] == 4
        assert cap["free_helium_net"] == free_net
        assert cap["paid_shared_net"] == paid_net
        assert cap["headroom"] == cap["physical_headroom"]
    assert (n["headroom"], h["headroom"]) == (n_result, h_result)
    assert n_result + max(0, h_result - free_net) <= paid_net


def test_free_only_and_uncapped_cases(store):
    now = END-30
    totals = {NEON: model(3, lanes=3), HELIUM: model(4, lanes=6)}
    store.save_matrix_snapshots(totals, now=now, shared_paid_non4c_lanes=4, free_helium_lanes=3)
    assert not capacity(store, NEON, now)["shared_cap_applied"]
    assert capacity(store, HELIUM, now)["headroom"] == 4
    store.save_matrix_snapshots(totals, now=now, shared_paid_non4c_lanes=0, free_helium_lanes=3)
    assert capacity(store, NEON, now)["headroom"] == 0
    assert capacity(store, HELIUM, now)["headroom"] == 3


def test_refresh_single_flight_pre_post_and_read_only(store):
    asyncio.run(_check_refresh(store))


async def _check_refresh(store):
    attempt(store, 1, "old", 20)
    entered, release = asyncio.Event(), asyncio.Event()
    ids = [f"settled-{i}" for i in range(2100)]
    matrix = dict(pt_date=DAY, pool_totals={CARBON: model(), NEON: model(), HELIUM: model()},
                  settled_lease_ids=ids, shared_paid_non4c_lanes=4, free_helium_lanes=3)

    async def fetch(*, sync_caps):
        assert not sync_caps
        entered.set()
        await release.wait()
        return matrix

    fetcher = AsyncMock(side_effect=fetch)
    store.set_matrix_refresher(fetcher)
    first = asyncio.create_task(store.refresh_upstream_matrix())
    await asyncio.wait_for(entered.wait(), 2)
    others = [asyncio.create_task(store.refresh_upstream_matrix()) for _ in range(4)]
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    attempt(store, 2, "settled-0", 30)
    attempt(store, 3, "new", 2)
    attempt(store, 4, "", 4)
    release.set()
    assert all(item == matrix for item in await asyncio.gather(*others))
    fetcher.assert_awaited_once()
    with closing(store._connect()) as conn:
        samples = conn.execute("SELECT payload,watermarks FROM matrix_snapshots").fetchall()
    assert len(samples) == 3
    for raw, marks in samples:
        snap = json.loads(raw)
        assert set(snap["settled_lease_ids"]) == set(ids)
        assert (snap["shared_paid_non4c_lanes"], snap["free_helium_lanes"]) == (4, 3)
        assert json.loads(marks) == {"w_pre": {"local": 1}, "w_post": {"local": 4}}
    attempt(store, 5, "settled-2099", 10)
    assert capacity(store)["delta_slots"] == 2
    matrix["pool_totals"][CARBON] = model(10)
    await store.refresh_upstream_matrix(sync_caps=False)
    assert capacity(store)["headroom"] == 98
    await store.refresh_upstream_matrix()
    assert capacity(store)["headroom"] == 10


def test_totals_only_admin_post_cannot_overwrite_complete_sample(store):
    async def check():
        matrix = dict(pt_date=DAY, pool_totals={NEON: model(12)}, settled_lease_ids=["done"],
                      shared_paid_non4c_lanes=3, free_helium_lanes=0)
        fetch = AsyncMock(return_value=matrix)
        store.set_matrix_refresher(fetch)
        await store.refresh_upstream_matrix()
        matrix["pool_totals"] = {NEON: model(8)}
        store.sync_upstream_pool_totals({NEON: model(99)}, watermarks=store.attempt_watermarks())
        assert capacity(store, NEON)["headroom"] == 12
        await store._matrix_task
        assert fetch.await_count == 2
        assert capacity(store, NEON)["headroom"] == 8
        attempt(store, 1, "done", 4, bid=NEON)
        assert capacity(store, NEON)["delta_slots"] == 0

    asyncio.run(check())


def test_direct_uses_joint_cap_and_same_write_transaction(store, monkeypatch):
    now = END-60
    store.save_matrix_snapshots({NEON: model(), HELIUM: model()}, now=now,
                                shared_paid_non4c_lanes=3, free_helium_lanes=0)
    original = store.pool_capacity
    checked = []

    def inspect(conn, *args, **kwargs):
        assert conn.in_transaction
        checked.append(conn)
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(store, "pool_capacity", inspect)
    with pytest.raises(ValueError, match=REJECT):
        store.grant_direct_ticket(DID, NEON, 4, now=now, duration_minutes=30)
    store.grant_direct_ticket(DID, NEON, 3, now=now, duration_minutes=30)
    with pytest.raises(ValueError, match=REJECT):
        store.grant_direct_ticket(OTHER, HELIUM, 3, now=now, duration_minutes=30)
    assert len(checked) == 3
    with closing(store._connect()) as conn:
        assert [tuple(r) for r in conn.execute("SELECT discord_id,granted_quota FROM quota_grants")] == [(DID, 3)]


def test_blocked_and_insufficient_manual_grants_roll_back(store):
    source = grant(store, CARBON, 5, idx=1, status="returned")
    with pytest.raises(ValueError, match=REJECT):
        store.grant_direct_ticket(DID, CARBON, 1)
    store.save_matrix_snapshots({CARBON: model(9, available_accounts=0)})
    with pytest.raises(ValueError, match=REJECT):
        store.grant_direct_ticket(DID, CARBON, 1, compensate_from=("grants", source))
    store.save_matrix_snapshots({CARBON: model(4)})
    with pytest.raises(ValueError, match=REJECT):
        store.grant_direct_ticket(DID, CARBON, 5, compensate_from=("grants", source))
    store.grant_direct_ticket(DID, CARBON, 4, compensate_from=("grants", source))
    assert capacity(store)["headroom"] == 0
    with pytest.raises(ValueError, match=REJECT):
        store.grant_direct_ticket(DID, CARBON, 1)
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT compensated FROM quota_grants WHERE id=?", (source,)).fetchone()[0] == 1
        assert conn.execute("SELECT granted_quota FROM quota_grants WHERE window_idx=0").fetchone()[0] == 4


def test_batch_compensation_is_cumulative_even_across_replacements(store, monkeypatch):
    store.save_matrix_snapshots({CARBON: model(6)})
    with closing(store._connect()) as conn, conn:
        ids = [conn.execute("""INSERT INTO lottery_applications
            (pt_date,window_idx,discord_id,bucket_id,requested_quota,status)
            VALUES(?,?,?,?,3,'lost')""", (DAY, i, did, CARBON)).lastrowid
            for i, did in enumerate((DID, DID, OTHER), 1)]
    body = dict(ids=ids, kind="applications", action="compensate_direct", quota=3)
    sql = []
    connect = store._connect

    def traced():
        conn = connect()
        conn.set_trace_callback(sql.append)
        return conn

    monkeypatch.setattr(store, "_connect", traced)
    assert panels.lottery_action(store, body, ids[0])["granted_quota"] == 3
    assert panels.lottery_action(store, body, ids[1])["granted_quota"] == 3
    with pytest.raises(ValueError, match=REJECT):
        panels.lottery_action(store, body, ids[2])
    assert sql.count("BEGIN IMMEDIATE") == 1
    with closing(store._connect()) as conn:
        assert [r[0] for r in conn.execute("SELECT compensated FROM lottery_applications ORDER BY id")] == [1, 1, 0]
        assert conn.execute("SELECT SUM(granted_quota) FROM quota_grants").fetchone()[0] == 3


def test_orphan_system_compensation_is_exempt_and_idempotent(store):
    source = grant(store, CARBON, 4, idx=1, status="expired")
    lease(store, "orphan", 2, natural=f"{DAY}|1|{DID}|{CARBON}", state="orphaned_locked")
    with pytest.raises(ValueError, match=REJECT):
        panels.lottery_action(store, dict(action="compensate_direct", quota=2), source)
    assert store.refund_orphaned_locked_leases() == 1
    assert store.refund_orphaned_locked_leases() == 0
    with closing(store._connect()) as conn:
        comp = conn.execute("SELECT * FROM quota_grants WHERE window_idx<0").fetchone()
        assert comp["granted_quota"] == 2 and comp["expires_at"] == TS + 86400
        assert conn.execute("SELECT compensated FROM quota_grants WHERE id=?", (source,)).fetchone()[0] == 0


@pytest.mark.parametrize("chat", [True, False])
def test_proxy_overwrites_untrusted_lease_header(monkeypatch, chat):
    path = "v1/chat/completions" if chat else f"v1beta/models/{CARBON}:generateContent"
    request = SimpleNamespace(method="POST", headers={"x-zy-lease-id": "forged"},
                              body=AsyncMock(return_value=b'{"model":"pg-gemini-4-carbon"}'))
    gw = Mock(_shutting_down=False, _stats={"requests": 0}, _inflight_ops={}, FORCE_THINKING=False)
    gw.contextlib, gw.json = contextlib, json
    gw._fwd_headers.return_value = request.headers
    gw._upstream_headers.side_effect = lambda headers, **kw: headers
    gw._target.return_value = "http://offline/" + path
    gw._parse_gemini_route.return_value = (not chat, False, CARBON)
    gw._slug_of.return_value = ""
    gw._quick_guard.return_value = None
    gw._verify_any_key = AsyncMock(return_value=({"key_id": "id", "name": "name", "discord_id": DID}, None))
    gw._model_of.return_value = CARBON
    gw.is_retired_ai_studio_model.return_value = False
    gw.zy_resolve_bucket.return_value = CARBON
    gw._cache_base_model.return_value = None
    gw.cache_store.take.return_value = None
    reservation = SimpleNamespace(lease_id="trusted")
    gw.zy_db.get_store.return_value.peer.reserve_request = AsyncMock(
        return_value=SimpleNamespace(allowed=True, reservation=reservation))
    gw._client.request = AsyncMock(side_effect=OSError("offline"))
    settlement = Mock(settle_once=AsyncMock())
    monkeypatch.setattr(proxy_keepalive, "gw", lambda: gw)
    monkeypatch.setattr(proxy_keepalive, "forwarding_blocked", lambda store: False)
    monkeypatch.setattr(proxy_keepalive, "_ProxySettlement", lambda *args, **kwargs: settlement)
    monkeypatch.setattr(proxy_keepalive, "_wait_first", lambda request, task: task)
    asyncio.run(proxy_keepalive.proxy(request, path))
    headers = gw._client.request.await_args.kwargs["headers"]
    assert [v for k, v in headers.items() if k.lower() == "x-zy-lease-id"] == ["trusted"]
