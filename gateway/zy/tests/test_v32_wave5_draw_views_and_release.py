"""Offline Wave 5 draw, read-only view and grant generation contracts."""
import asyncio
import hashlib
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.zy import db, discord_auth, routes
from gateway.zy.time_utils import BJT_TZ, bjt_date_key

C, N, H = "pg-gemini-4-carbon", "pg-gemini-4-neon", "pg-gemini-helium"
MODELS = (C, N, H)
DID, SECOND, THIRD = "100000000000000001", "100000000000000002", "100000000000000003"
END = datetime(2026, 2, 2, 9, 30, tzinfo=BJT_TZ).timestamp()
DAY = bjt_date_key(END)
PUBLIC = set("""id display_name health bottleneck_axis cooling_accounts available_accounts eligible_accounts
    req_remaining_pct token_remaining_pct pool_remaining_pct window_pool block_reason sampled_at
    next_reset_bjt_label ticket_tokens max_input_tokens""".split())
FUNNEL = set("""settled_effective_remaining u_snap delta_slots u_net available_lanes time_cap shared_paid_non4c_lanes
    paid_shared_time_cap free_helium_time_cap shared_cap_applied gross_slots idle_tickets idle_slots
    manual_active_included active_reserved_slots raw_headroom headroom physical_headroom rem_pots available
    window_pool block_reason sampled_at snapshot_age_sec""".split())


def open_store(root):
    return db.ZyStore(root / "wave5.db", data_dir=root)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "local-offline" * 5)
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setattr(time, "time", lambda: END)
    result = open_store(tmp_path)
    monkeypatch.setattr(routes, "get_store", lambda: result)
    result.set_settings({"lottery_window_times_bjt": "09:00,12:00", "lottery_window_minutes": 30})
    for i, did in enumerate((DID, SECOND, THIRD)):
        result.issue_or_get_discord_key(discord_id=did, username=f"local{i}", guild_id="offline")
    return result


def sample(store, ts, bids=MODELS, amount=300, **overrides):
    payload = dict(limit=600, remaining=amount, effective_remaining=amount, settled_effective_remaining=amount,
                   available_accounts=4, available_lanes=4, eligible_accounts=6, cooling_accounts=2,
                   bottleneck_axis="tokens", token_limit=1000, tokens_remaining=250)
    store.save_matrix_snapshots({bid: {**payload, **overrides} for bid in bids}, now=ts,
                                shared_paid_non4c_lanes=6, free_helium_lanes=3)


def prepare(store, bids=MODELS, end=END):
    store.tick_lottery_and_audits(now=end - 60)
    sample(store, end - 60)
    for did, bid in zip((DID, SECOND, THIRD), bids):
        store.submit_or_update_lottery_application(did, bid, 10, now=end - 60)


def window(store, ts, idx=1, *, admin=False):
    views = store.get_admin_lottery_activity(now=ts) if admin else store.get_portal_lottery_state(DID, now=ts)
    return next(w for w in views["windows"] if w["window_idx"] == idx and w["bjt_date"] == DAY)


def query(store, sql):
    with closing(store._connect()) as conn:
        return [tuple(row) for row in conn.execute(sql)]


def test_partial_retry_across_restart_and_no_duplicate_draw(store, tmp_path, monkeypatch):
    assert DAY != db.pt_date_key(END)
    prepare(store)
    assert window(store, END-1)["state"] == "open"
    assert window(store, END-1, 2)["state"] == "upcoming"
    run = Mock(wraps=db.run_weighted_bucket_draw)
    monkeypatch.setattr(db, "run_weighted_bucket_draw", run)
    sample(store, END-2, (C,))
    sample(store, END-2.01, (N,))
    sample(store, END+11, (H,))
    assert not store.tick_lottery_and_audits(now=END)["settled_windows"]
    first = window(store, END, admin=True)
    assert first["state"] == "awaiting_snapshot" and first["server_seed"] is None
    assert set(first["summary"]) == {C}
    assert first["summary"][C]["rem_pots"] == 2
    assert query(store, "SELECT status FROM lottery_applications ORDER BY id") == [
        ("won",), ("pending",), ("pending",)]
    store = open_store(tmp_path)
    sample(store, END+10, (N,))
    store.tick_lottery_and_audits(now=END+10)
    second = window(store, END+10, admin=True)
    assert second["summary"][C] == first["summary"][C]
    assert second["summary"][N]["rem_pots"] == 2
    assert second["state"] == "awaiting_snapshot"
    assert store.tick_lottery_and_audits(now=END+20)["settled_windows"] == [(DAY, 1)]
    assert window(store, END+20)["state"] == "settled"
    assert not store.tick_lottery_and_audits(now=END+21)["settled_windows"]
    assert [call.kwargs["bucket_id"] for call in run.call_args_list] == list(MODELS)
    assert query(store, "SELECT pt_date,granted_quota FROM quota_grants") == [(DAY, 10)] * 3


@pytest.mark.parametrize("all_void", [True, False])
def test_deadline_exempt_final_pot_and_streak(store, tmp_path, all_void):
    store.set_settings({"lottery_window_times_bjt": "09:00"})
    prepare(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET daily_loss_streak=3,loss_streak_date=?", (DAY,))
    if not all_void:
        sample(store, END, (C,))
    store.tick_lottery_and_audits(now=END)
    store = open_store(tmp_path)
    store.tick_lottery_and_audits(now=END+119.99)
    assert window(store, END+119.99)["state"] == "awaiting_snapshot"
    sample(store, END+120)
    store.tick_lottery_and_audits(now=END+120)
    final = window(store, END+120)
    assert final["state"] == ("void_unsettled" if all_void else "settled")
    void = MODELS if all_void else (N, H)
    assert all(final["summary"][bid]["void_outage"] is True for bid in void)
    assert query(store, """SELECT a.bucket_id,a.note,u.daily_loss_streak FROM lottery_applications a
        JOIN discord_users u USING(discord_id) WHERE a.status='cancelled_outage' ORDER BY a.id""") == [
        (bid, "开奖快照超时免责流局", 3) for bid in void]
    assert query(store, "SELECT COUNT(*) FROM lottery_applications WHERE status IN ('won','lost')") == [
        (3-len(void),)]
    assert query(store, "SELECT DISTINCT bucket_id FROM quota_grants") == ([] if all_void else [(C,)])
    assert not query(store, "SELECT * FROM penalty_events")
    store.tick_lottery_and_audits(now=END+135)
    assert window(store, END+135) == final


def test_bjt_midnight_preserves_schedule_identity(store):
    store.set_settings({"lottery_window_times_bjt": "23:45"})
    close = datetime(2026, 2, 3, 0, 15, tzinfo=BJT_TZ).timestamp()
    prepare(store, (C,), close)
    assert bjt_date_key(close) != DAY
    assert window(store, close-1)["state"] == "open"
    store.tick_lottery_and_audits(now=close)
    assert window(store, close)["state"] == "awaiting_snapshot"
    sample(store, close+10)
    store.tick_lottery_and_audits(now=close+10)
    assert window(store, close+10)["state"] == "settled"
    assert query(store, "SELECT pt_date,status FROM lottery_applications") == [(DAY, "won")]


def test_pt_midnight_clips_deadline_and_never_borrows_new_day(store):
    reset = db.next_pt_midnight_ts(END)
    store.set_settings({"lottery_window_times_bjt": "15:30"})
    prepare(store, (C,), reset-300)
    store.admin_force_settle_open_window(now=reset-10)
    assert window(store, reset-1)["state"] == "awaiting_snapshot"
    sample(store, reset)
    store.tick_lottery_and_audits(now=reset)
    assert window(store, reset)["state"] == "void_unsettled"
    assert query(store, "SELECT status FROM lottery_applications") == [("cancelled_outage",)]
    assert not query(store, "SELECT * FROM quota_grants")


@pytest.mark.parametrize("action", ["settle_now", "force", "bonus"])
def test_manual_closes_wait_for_strong_snapshot(store, action):
    idx, close = 1, END-30
    if action == "bonus":
        extra = store.admin_open_bonus_window(now=END+60, duration_minutes=5)
        idx, close = extra["window_idx"], extra["end_ts"]
        store.tick_lottery_and_audits(now=close)
    else:
        prepare(store, (C,))
        if action == "settle_now":
            store.admin_window_action(idx, action, now=close)
        else:
            store.admin_force_settle_open_window(now=close)
    assert window(store, close, idx)["state"] == "awaiting_snapshot"
    sample(store, close+10, amount=0)
    store.tick_lottery_and_audits(now=close+10)
    assert window(store, close+10, idx)["state"] == "settled"
    if action != "bonus":
        assert query(store, "SELECT status FROM lottery_applications") == [("lost",)]


def test_runtime_samples_outside_writer_and_retries_at_ten_seconds(store):
    prepare(store, (C,))
    times = []

    async def refresh(*, sync_caps):
        assert sync_caps
        with closing(store._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
        times.append(tick)
        if len(times) == 1:
            raise TimeoutError("offline")
        sample(store, tick)

    store.refresh_upstream_matrix = refresh
    for tick in (END, END+5, END+10, END+15):
        asyncio.run(store.peer.tick(now=tick))
    assert times == [END, END+10]
    assert window(store, tick)["state"] == "settled"
    assert query(store, "SELECT status FROM lottery_applications") == [("won",)]


@pytest.fixture
def client(store, monkeypatch):
    def upstream(request):
        assert request.method == "GET"
        if request.url.path == "/api/accounts":
            return httpx.Response(200, json=[{"id": "tester.json"}])
        if request.url.path == "/rotation":
            return httpx.Response(200, json={"accounts": {"tester": {"tier_checked_at": END-8}}})
        if request.url.path == "/rotation/matrix":
            return httpx.Response(200, json={
                "sampled_at": END-7, "pt_date": db.pt_date_key(END),
                "accounts": [{"account_id": "tester", "tier_reconcile_status": "verified"}],
                "pool_totals": {C: {"remaining": 1}},
            })
        return httpx.Response(200, json={})

    monkeypatch.setattr(routes.vps_monitor, "get_vps_metrics", lambda: {})
    monkeypatch.setattr(routes.vps_monitor, "_proc_running", lambda _: False)
    transport = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = FastAPI()
    app.include_router(routes.build_zy_router(
        get_http_client=lambda: transport, require_admin_api=lambda request: None,
        admin_cookie_ok=lambda request: True, get_admin_csrf=lambda request: "",
        get_upstream_url=lambda: "https://offline.invalid", get_upstream_admin_token=lambda: "offline",
        is_https_request=lambda request: False,
    ))
    try:
        with TestClient(app) as browser:
            browser.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session(
                DID, session_ver=store.get_discord_user(DID)["session_ver"]))
            yield browser
    finally:
        asyncio.run(transport.aclose())


def guard_reads(store, monkeypatch):
    connect = store._connect
    writes = []

    def authorize(op, table, *args):
        if op in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            writes.append(table)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def reader():
        conn = connect()
        conn.execute("PRAGMA query_only=ON")
        conn.set_authorizer(authorize)
        return conn

    def forbidden(*args, **kwargs):
        pytest.fail("GET attempted maintenance")

    monkeypatch.setattr(store, "_connect", reader)
    for name in ("tick_lottery_and_audits", "_decay_locked", "record_vps_metrics_sample",
                 "save_matrix_snapshots", "sync_upstream_pool_totals", "refresh_upstream_matrix"):
        monkeypatch.setattr(store, name, forbidden)
    return writes


def test_views_read_only_even_with_due_draw_and_decay(store, client, monkeypatch):
    prepare(store, (C,))
    sample(store, END)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET penalty_stacks=1,last_violation_at=?", (END-300000,))
    writes = guard_reads(store, monkeypatch)
    assert store.standing_notice(DID)["penalty_stacks"] == 1
    assert store.get_admin_lottery_activity()["windows"][0]["state"] == "awaiting_snapshot"
    for path in ("lottery", "lottery/state", "me", "lottery/arena", "records", "layout-prefs"):
        result = client.get("/api/portal/" + path)
        assert result.status_code == 200, result.text
        data = result.json()
        if path == "me":
            data = data["lottery"]
        for pool in data.get("pools", []):
            assert not (FUNNEL - PUBLIC).intersection(pool)
            assert PUBLIC <= pool.keys()
    status = client.get("/api/portal/status").json()["buckets"]
    assert {p["id"] for p in status} == set(MODELS)
    assert all(p.keys() == PUBLIC for p in status)
    for p in status:
        assert p["sampled_at"] == END and p["bottleneck_axis"] == "tokens" and p["cooling_accounts"] == 2
        assert p["token_remaining_pct"] == 25 and p["req_remaining_pct"] == 50
        assert (p["ticket_tokens"], p["max_input_tokens"]) == (
            (80000, 120000) if p["id"] == C else (100000, 200000))
    assert client.get("/__zy/admin/lottery/items?kind=applications").json()["items"][0]["status"] == "pending"
    for path in ("overview", "layout-prefs", "settings", "vps/history", "security/penalties", "keys-overview"):
        assert client.get("/__zy/admin/" + path).status_code == 200
    accounts = client.get("/__zy/admin/accounts").json()
    assert accounts["matrix"]["pool_totals"][C]["remaining"] == 1
    assert accounts["snapshot_fresh"] and accounts["snapshot_age_sec"] == 7 and accounts["sampled_at"] == END-7
    assert accounts["accounts"][0]["tier_checked_at"] == END-8
    assert accounts["accounts"][0]["tier_reconcile_status"] == "verified"
    admin = client.get("/__zy/admin/lottery/overview").json()
    assert "pool_safety_ratio" not in admin["config"]
    assert len(admin["pools"]) == 3
    for p in admin["pools"]:
        assert FUNNEL <= p.keys()
        assert p["window_pool"] == p["available"] == p["headroom"] // p["rem_pots"]
        assert p["window_pool"] == next(x["window_pool"] for x in status if x["id"] == p["id"])
    assert query(store, "SELECT status FROM lottery_applications") == [("pending",)]
    assert not writes


def test_cold_views_and_retired_settings(store, client):
    assert store.get_portal_lottery_state(DID)["windows"] == []
    assert all(p["block_reason"] == "snapshot_unavailable" for p in store.portal_pool_status())
    assert not query(store, "SELECT * FROM lottery_windows")
    retired = dict(lottery_pool_safety_ratio=0.3, pool_safety_ratio=0.4, daily_pool_override=1)
    config = client.post("/__zy/admin/lottery/config", json={**retired, "window_minutes": 20}).json()
    assert config["config"]["window_minutes"] == 20 and not retired.keys() & config["config"].keys()
    assert config["activity"]["windows"]
    assert client.post("/__zy/admin/settings", json=retired).status_code == 200
    assert client.post("/__zy/admin/buckets", json={"id": C, **retired}).status_code == 200
    assert not retired.keys() & dict(query(store, "SELECT key,value FROM system_settings")).keys()
    assert query(store, f"SELECT daily_pool_override FROM model_buckets WHERE id='{C}'") == [(-1,)]


def test_multigrant_history_and_inflight(store, client):
    prepare(store, (C,))
    sample(store, END)
    store.tick_lottery_and_audits(now=END)
    reset = db.next_pt_midnight_ts(END)
    store.grant_direct_ticket(DID, H, 10, window_idx=-1, expires_at=reset+800)
    sample(store, END, (H,), all_daily_exhausted=True)
    with closing(store._connect()) as conn, conn:
        conn.execute("""UPDATE quota_grants SET used_valid=1,reclaimed_quota=2,returned_quota=1,
            orphaned_locked_quota=1 WHERE window_idx=1""")
        row = conn.execute("SELECT * FROM quota_grants WHERE window_idx=1").fetchone()
        for gen in (row["grant_gen"], row["grant_gen"]+1):
            conn.execute("""INSERT INTO quota_grant_leases(lease_id,natural_key,bucket_id,grant_gen,
                write_epoch,origin_node,origin_boot_seq,is_admin_lease,cost,est_slots_bound,created_at,
                updated_at,state,reserve_cost) VALUES(?,?,?,?,1,'test',1,0,2,2,?,?,'reserved',2)""",
                         (f"lease{gen}", store.grant_key(row), C, gen, END, END))
    fields = set("""id grant_id grant_gen pt_date window_idx bucket_id bucket_name granted_quota eff_limit
        used_valid returned_quota reclaimed_quota orphaned_locked_quota inflight_reserved remaining_quota
        spendable_now status is_paused source expires_at can_early_return early_return_deadline_ts""".split())
    for path in ("me", "lottery/state", "lottery"):
        data = client.get("/api/portal/" + path).json()
        me = data.get("lottery", data)["my_status"]
        one, two = me["active_grants"]
        assert fields <= one.keys() and fields <= two.keys()
        assert me["active_grant"] == one and one["source"] == "lottery"
        assert one["eff_limit"] == 6 and one["remaining_quota"] == 5
        assert one["inflight_reserved"] == 2 and one["spendable_now"] == 3 and not one["can_early_return"]
        assert two["source"] == "compensation" and two["is_paused"] and two["spendable_now"] == 0
    history = client.get("/api/portal/records").json()["lottery_history"]
    assert {r["source"]: (r["reclaimed_quota"], r["grant_gen"]) for r in history} == {
        "lottery": (2, 1), "compensation": (0, 1)}
    url = "/api/portal/lottery/release"
    assert client.post(url, json={"grant_id": one["id"], "grant_gen": 1}).status_code == 400
    assert client.post(url, json={"grant_id": two["id"], "grant_gen": 1}).json()["returned"] == 10


def test_release_rejects_invalid_and_stale_pairs_without_fallback(store, client):
    sample(store, END)
    gid = store.grant_direct_ticket(DID, C, 10)["id"]
    other = store.grant_direct_ticket(SECOND, C, 10)["id"]
    url = "/api/portal/lottery/release"
    assert client.post(url).status_code == 400
    assert client.post(url, content="{", headers={"content-type": "application/json"}).status_code == 400
    pair = {"grant_id": gid, "grant_gen": 1}
    for body in ([], {}, {"grant_id": gid}, {"grant_gen": 1}, *(
            {**pair, key: value} for key in pair for value in (None, True, False, 1.0, "1", [], {}))):
        assert client.post(url, json=body).status_code == 400
    assert store.grant_direct_ticket(DID, C, 20)["id"] == gid
    current = dict(pair, grant_gen=2)
    conflict = {"ok": False, "message": "票据状态已变更，请刷新后重试"}
    for body in (pair, dict(pair, grant_id=other), dict(current, grant_id=999)):
        response = client.post(url, json=body)
        assert response.status_code == 409 and response.json() == conflict
    grant = client.get("/api/portal/me").json()["lottery"]["my_status"]["active_grant"]
    assert grant["source"] == "manual" and grant["grant_gen"] == 2 and grant["spendable_now"] == 20
    assert client.post(url, json=current).json()["returned"] == 20
    duplicate = client.post(url, json=current)
    assert duplicate.status_code == 409 and duplicate.json() == conflict
    history = client.get("/api/portal/records").json()["lottery_history"]
    assert [(r["source"], r["grant_gen"], r["returned_quota"]) for r in history] == [("manual", 2, 20)]
