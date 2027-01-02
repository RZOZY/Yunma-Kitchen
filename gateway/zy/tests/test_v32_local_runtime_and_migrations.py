"""V3.2 single-node upgrade and read-only HTTP contracts, entirely offline."""
import asyncio
import json
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway._gw import edge_check
from gateway.zy import admin_auth, db, routes
from gateway.zy.local_runtime import LocalRuntime

NODE = "yunmao-aws-jp"
DID = "123456789012345678"
ACTIVE = "pg-gemini-helium"
RETIRED = "pg-gemini-4-hydrogen"
STANDALONE = {"enabled": False, "mode": "standalone", "node_id": NODE}
PANELS = (
    ("admin", "mihomo", "flc-speed-wave", "flc-kernel"),
    ("admin", "monitor", "mon-dual-nodes", "mon-kpis"),
    ("admin", "logs", "log-history", "log-today"),
    ("portal", "records", "rec-overview", "rec-filters"),
)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_NODE_ID", NODE)
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "offline-only" * 6)
    monkeypatch.delenv("SITE_MAINTENANCE_CLOSED", raising=False)


def open_store(root, config=None):
    return db.ZyStore(root / "gateway.db", data_dir=root, peer_config=config)


@pytest.fixture
def store(tmp_path, monkeypatch):
    result = open_store(tmp_path)
    monkeypatch.setattr(routes, "get_store", lambda: result)
    return result


def read_only(store, monkeypatch):
    original = store._connect
    writes = []

    def authorize(op, name, *args):
        if op in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            writes.append((op, name))
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def connect():
        conn = original()
        conn.execute("PRAGMA query_only=ON")
        conn.set_authorizer(authorize)
        return conn

    monkeypatch.setattr(store, "_connect", connect)
    return writes


@pytest.mark.parametrize("raw,expected", [
    (None, "0"), ("0", "0"), ("1", "1"), ("true", "1"), ("false", "1"),
    (" 0 ", "1"), ("", "1"), ("invalid", "1"),
])
def test_maintenance_seed_once_and_preserve_on_restart(tmp_path, monkeypatch, raw, expected):
    if raw is not None:
        monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", raw)
    store = open_store(tmp_path)
    assert store.get_setting("site_maintenance_closed") == expected
    assert store.is_maintenance_closed() is (expected == "1")
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0" if expected == "1" else "1")
    assert open_store(tmp_path).get_setting("site_maintenance_closed") == expected


def test_maintenance_missing_malformed_and_read_errors_fail_closed(store, tmp_path, monkeypatch):
    for value in ("false", " 0", "0 ", "", "00", "no", "broken"):
        store.set_settings({"site_maintenance_closed": value})
        assert store.is_maintenance_closed() is True
    assert open_store(tmp_path).get_setting("site_maintenance_closed") == "broken"
    with closing(store._connect()) as conn, conn:
        conn.execute("DELETE FROM system_settings WHERE key='site_maintenance_closed'")
    assert store.is_maintenance_closed() is True
    for error in (sqlite3.OperationalError("locked"), ValueError("malformed"), OSError("disk")):
        monkeypatch.setattr(store, "get_setting", Mock(side_effect=error))
        assert store.is_maintenance_closed() is True


@pytest.mark.parametrize("keywords,expected", [
    ("JP|TW", "TW|台湾"), ("日本|台湾", "TW|台湾"), ("jp", "TW|台湾"), ("^TW Fixed 2$", "^TW Fixed 2$"),
])
def test_upgrade_settings_and_legacy_attempts(store, tmp_path, keywords, expected):
    retired = {"lottery_pool_safety_ratio": ".85", "cluster_primary_node": "previous"}
    with closing(store._connect()) as conn, conn:
        conn.executemany("INSERT INTO system_settings(key,value) VALUES(?,?)", retired.items())
        conn.execute("UPDATE system_settings SET value=? WHERE key='mihomo_region_allow_keywords'", (keywords,))
        conn.execute("ALTER TABLE upstream_attempt_events DROP COLUMN lease_id")
        conn.execute("INSERT INTO upstream_attempt_events VALUES('previous',42,'2026-10-01',?,2,1)", (RETIRED,))
    upgraded = open_store(tmp_path)
    assert upgraded.get_setting("mihomo_region_allow_keywords") == expected
    assert retired.keys().isdisjoint(upgraded.get_all_settings())
    assert retired.keys().isdisjoint(upgraded.set_settings(retired))
    with closing(upgraded._connect()) as conn:
        columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(upstream_attempt_events)")}
        column = columns["lease_id"]
        assert (column["type"], column["notnull"], column["dflt_value"]) == ("TEXT", 1, "''")
        assert tuple(conn.execute("SELECT origin_node,node_seq,lease_id FROM upstream_attempt_events").fetchone()) == (
            "previous", 42, "")


def insert_pref(conn, key, surface, page, panel, pin, revision=3):
    conn.execute("""INSERT INTO ui_layout_prefs(subject_key,surface,page_id,panel_id,pin_mode,revision)
                    VALUES(?,?,?,?,?,?)""", (key, surface, page, panel, pin, revision))


def test_all_four_merges_are_atomic_once_and_get_is_read_only(store, tmp_path, monkeypatch):
    with closing(store._connect()) as conn, conn:
        for surface, page, old, target in PANELS:
            key = "admin:global" if surface == "admin" else "user:" + DID
            insert_pref(conn, key, surface, page, old, 1)
            insert_pref(conn, key, surface, page, target, 0, 7)
    # Force a failure after panel inheritance, then verify the transaction rolled back.
    with monkeypatch.context() as patch:
        patch.setattr(store, "_migrate_pre_blacklist_locked", Mock(side_effect=ValueError("aborted")))
        with pytest.raises(ValueError, match="aborted"):
            store._init_db()
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ui_layout_prefs").fetchone()[0] == 8
    for _ in range(2):
        store = open_store(tmp_path)
        with closing(store._connect()) as conn:
            rows = {tuple(r) for r in conn.execute(
                "SELECT surface,page_id,panel_id,pin_mode,revision FROM ui_layout_prefs")}
            assert rows == {(surface, page, target, 1, 8) for surface, page, _, target in PANELS}
    writes = read_only(store, monkeypatch)
    assert len(store.get_layout_prefs("admin:global", "admin")["items"]) == 3
    assert store.get_layout_prefs("user:" + DID, "portal")["items"][0]["panel_id"] == "rec-filters"
    assert not writes


def test_panel_inheritance_respects_pin_subject_and_reset_barriers(store, tmp_path):
    with closing(store._connect()) as conn, conn:
        for suffix, pin in enumerate((1, 0, -1, 1)):
            key = "user:" + DID + str(suffix)
            insert_pref(conn, key, "portal", "records", "rec-overview", pin)
            if suffix == 1:
                insert_pref(conn, key, "portal", "records", "rec-filters", -1, 8)
            if suffix == 3:
                conn.execute("""INSERT INTO ui_layout_subjects(subject_key,surface,reset_epoch)
                                VALUES(?,'portal',1)""", (key,))
        insert_pref(conn, "admin:global", "admin", "logs", "rec-overview", 1)
    upgraded = open_store(tmp_path)
    with closing(upgraded._connect()) as conn:
        rows = {tuple(r) for r in conn.execute(
            "SELECT subject_key,panel_id,pin_mode,revision FROM ui_layout_prefs")}
    assert rows == {("user:" + DID + "0", "rec-filters", 1, 4),
                    ("user:" + DID + "1", "rec-filters", -1, 8),
                    ("admin:global", "rec-overview", 1, 3)}


def insert_lease(conn, lease_id, *, node=NODE, state="reserved", epoch=1, ts=1, natural="", bid=ACTIVE):
    conn.execute("""INSERT INTO quota_grant_leases
        (lease_id,natural_key,bucket_id,grant_gen,write_epoch,origin_node,origin_boot_seq,is_admin_lease,
         cost,est_slots_bound,created_at,updated_at,state,pt_date,subject_id)
        VALUES(?,?,?,1,?,?,0,?,1,1,?,?,?,?,?)""",
        (lease_id, natural, bid, epoch, node, int(not natural), ts, ts, state, db.pt_date_key(ts), DID))


def test_boot_lock_epoch_foreign_recovery_and_exactly_once_settlement(store, tmp_path):
    now = time.time()
    day = db.pt_date_key(now)
    with closing(store._connect()) as conn, conn:
        conn.execute("INSERT INTO gateway_local VALUES('epoch',7),('fenced',1)")
        conn.execute("""INSERT INTO quota_grants(pt_date,window_idx,discord_id,bucket_id,granted_quota)
                        VALUES(?,0,?,?,8)""", (day, DID, ACTIVE))
        insert_lease(conn, "old")
        insert_lease(conn, "foreign", node="previous", epoch=99)
        insert_lease(conn, "pending", node="previous", epoch=99, ts=now, natural=f"{day}|0|{DID}|{ACTIVE}")
        insert_lease(conn, "sidecar")
        insert_lease(conn, "memory")
        conn.execute("INSERT INTO pending_settlements VALUES(?,?)", (
            "pending", json.dumps(dict(lease_id="pending", state="committed", total_tokens=10))))
    config = db.PeerConfig(NODE, "secondary", "https://previous.invalid", "obsolete-secret-only")
    restored = open_store(tmp_path, config)
    peer = restored.peer
    assert isinstance(peer, LocalRuntime)
    assert peer.status() == STANDALONE and not peer.config.enabled
    assert peer.mode == "standalone" and not peer.enabled and not peer.is_fenced
    assert not hasattr(peer, "promote") and not hasattr(peer, "switch_primary")
    peer._save_sidecar(dict(lease_id="sidecar", state="released"))
    peer.retain_unsettled(dict(lease_id="memory", state="released"))
    peer.start_boot()
    try:
        assert peer.current_write_epoch == 7 and peer.node_boot_seq == 1
        with pytest.raises(OSError):
            store.peer.start_boot()
        with closing(restored._connect()) as conn:
            assert dict(conn.execute("SELECT lease_id,state FROM quota_grant_leases")) == {
                "old": "released", "foreign": "released", "pending": "reserved",
                "sidecar": "reserved", "memory": "reserved"}
        for _ in range(2):
            asyncio.run(peer.retry_settlements())
        assert not peer.pending_lease_ids()
        with closing(restored._connect()) as conn:
            assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (1, 1)
            assert conn.execute("SELECT COUNT(*) FROM upstream_attempt_events").fetchone()[0] == 1
            assert conn.execute("SELECT state FROM quota_grant_leases WHERE lease_id='pending'").fetchone()[0] == "committed"
            assert not conn.execute("SELECT 1 FROM quota_grant_leases WHERE state='reserved'").fetchone()
    finally:
        peer.close_boot()
    store.peer.start_boot()
    try:
        assert store.peer.node_boot_seq == 2
    finally:
        store.peer.close_boot()


def test_tick_retries_refunds_prunes_and_refreshes_only_when_due(store, monkeypatch):
    ts = time.time()
    old = ts - 40 * 86400
    day = db.pt_date_key(ts)
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grants(pt_date,window_idx,discord_id,bucket_id,granted_quota,
            orphaned_locked_quota) VALUES(?,0,?,?,8,1)""", (day, DID, ACTIVE))
        insert_lease(conn, "orphan", natural=f"{day}|0|{DID}|{ACTIVE}", state="orphaned_locked", ts=ts-10)
        insert_lease(conn, "queued")
        store.peer.tombstone(conn, "observed_ua", "old", old, persist=True)
        store.peer.tombstone(conn, "admin_passkey", "old", old)
        conn.execute("""INSERT INTO lottery_windows(pt_date,window_idx,start_ts,end_ts,server_seed,seed_hash)
                        VALUES(?,1,?,?,'test','hash')""", (day, ts-2, ts+1))
    store.peer._enqueue(dict(lease_id="queued", state="released"))
    refresh = AsyncMock()
    draw = Mock()
    prune = Mock(wraps=store.peer.prune_terminal_tables)
    monkeypatch.setattr(store, "refresh_upstream_matrix", refresh)
    monkeypatch.setattr(store, "tick_lottery_and_audits", draw)
    monkeypatch.setattr(store.peer, "prune_terminal_tables", prune)
    asyncio.run(store.peer.tick(now=ts))
    refresh.assert_not_awaited()
    draw.assert_called_once_with(now=ts, peer_ready=False)
    assert not store.peer.pending_lease_ids()
    asyncio.run(store.peer.tick(now=ts+1))
    refresh.assert_awaited_once_with(sync_caps=True)
    draw.assert_called_with(now=ts+1, peer_ready=True)
    prune.assert_called_once_with(ts)
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT orphaned_locked_quota FROM quota_grants").fetchone()[0] == 0
        assert conn.execute("SELECT resolution FROM quota_lease_refunds").fetchone()[0] == "restored_in_place"
        assert dict(conn.execute("SELECT lease_id,state FROM quota_grant_leases")) == {
            "orphan": "released", "queued": "released"}
        assert [r[0] for r in conn.execute(
            "SELECT entity_type FROM peer_tombstones WHERE entity_key='old'")] == ["admin_passkey"]


def test_old_ledgers_survive_upgrade_tick_and_new_log_with_retired_flags(store, tmp_path):
    now = time.time()
    old = now - 60 * 86400
    day = db.pt_date_key(old)
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grants(pt_date,window_idx,discord_id,bucket_id,granted_quota,
            used_valid,calls_valid,status,audit_status) VALUES(?,0,?,?,10,5,4,'expired','done')""",
            (day, DID, RETIRED))
        insert_lease(conn, "old", node="previous", state="committed", ts=old, bid=RETIRED)
        conn.execute("""INSERT INTO penalty_events(discord_id,pt_date,reason_code,delta_stacks,stacks_after)
                        VALUES(?,?,'historical',2,2)""", (DID, day))
        conn.execute("""INSERT INTO request_logs(ts,pt_date,discord_id,model,bucket_id)
                        VALUES(?,?,?,?,?)""", (old, day, DID, RETIRED, RETIRED))
    upgraded = open_store(tmp_path)
    asyncio.run(upgraded.peer.tick(now=now))
    upgraded.record_log(key_id="k", key_name="key", model=ACTIVE, discord_id=DID,
                        status_code=200, duration_ms=42, now=now)
    with closing(upgraded._connect()) as conn:
        assert tuple(conn.execute("SELECT bucket_id,used_valid,calls_valid FROM quota_grants").fetchone()) == (
            RETIRED, 5, 4)
        assert tuple(conn.execute("SELECT lease_id,origin_node FROM quota_grant_leases").fetchone()) == (
            "old", "previous")
        assert conn.execute("SELECT reason_code FROM penalty_events").fetchone()[0] == "historical"
    portal = upgraded.get_portal_user_records(DID, range_mode="all")
    for rows in (upgraded.query_logs(), portal["records"], portal["models"]):
        assert len(rows) == 2
        for row in rows:
            assert row["is_retired_model"] is (row["model"] == RETIRED)
    assert portal["lottery_history"][0]["is_retired_model"] is True
    assert upgraded.query_logs(model=RETIRED)[0]["pt_date"] == day


def test_legacy_reissues_keep_both_grants_and_only_current_buckets_are_active(store, tmp_path):
    with closing(store._connect()) as conn, conn:
        conn.execute("DROP INDEX uq_grant_natural")
        conn.executemany("""INSERT INTO quota_grants(pt_date,window_idx,discord_id,bucket_id,
            granted_quota,used_valid,calls_valid,created_at) VALUES('2025-03-01',0,?,?,8,?,?,?)""",
            [(DID, ACTIVE, 3, 2, 1), (DID, ACTIVE, 1, 1, 2)])
        conn.execute("INSERT INTO model_buckets(id,display_name) VALUES('custom','legacy')")
    upgraded = open_store(tmp_path)
    with closing(upgraded._connect()) as conn:
        rows = conn.execute("""SELECT COALESCE(legacy_window_idx,window_idx),status,used_valid,calls_valid
                               FROM quota_grants ORDER BY id""").fetchall()
        assert [tuple(r) for r in rows] == [(0, "expired", 3, 2), (0, "active", 1, 1)]
    assert {b["id"] for b in upgraded.list_buckets() if b["enabled"]} == {
        ACTIVE, "pg-gemini-4-carbon", "pg-gemini-4-neon"}


def test_only_local_vps_history_and_latest_sample(store):
    now = int(time.time() // 60) * 60
    store.record_vps_metrics_sample(NODE, {"cpu_percent": 12}, now=now-60)
    store.record_vps_metrics_sample("previous", {"cpu_percent": 98}, now=now)
    assert store.latest_vps_metrics()["node_id"] == NODE
    history = store.query_vps_metrics_history(now=now)
    assert set(history["series"]) == set(history["quota_map"]) == {NODE}
    assert history["series"][NODE][0]["cpu_percent"] == 12


def build_app(upstream):
    router = routes.build_zy_router(
        get_http_client=lambda: upstream, require_admin_api=lambda request: None,
        admin_cookie_ok=lambda request: True, get_admin_csrf=lambda request: "",
        get_upstream_url=lambda: "https://upstream.invalid/", get_upstream_admin_token=lambda: "offline",
        is_https_request=lambda request: False,
    )
    paths = {route.path for route in router.routes}
    assert not any(path.startswith("/__zy/peer/") for path in paths)
    assert "/__zy/admin/cluster/primary" not in paths
    app = FastAPI()
    app.include_router(router)
    return app


def test_edge_guard_rejects_retired_routes_before_dispatch(monkeypatch):
    async def unreachable(scope, receive, send):
        pytest.fail("retired route reached the application")

    monkeypatch.setattr(edge_check, "gw", lambda: SimpleNamespace(admin_auth=admin_auth))
    for host in ("loopback", "public", "unknown"):
        monkeypatch.setattr(edge_check, "_classify", lambda request: host)
        client = TestClient(edge_check.PublicDomainGuard(unreachable))
        assert client.get("/__zy/peer/ping").status_code == 404
        assert client.post("/__zy/peer/settle-lease").status_code == 404
        assert client.post("/__zy/admin/cluster/primary/").status_code == 404
        client.close()


def test_removed_endpoints_and_no_client_overview(store, monkeypatch):
    monkeypatch.setattr(routes.vps_monitor, "get_vps_metrics", lambda: {"cpu_percent": 10})
    with TestClient(build_app(None)) as client:
        for path in ("/__zy/peer/ping", "/__zy/peer/changes", "/__zy/peer/promote"):
            assert client.get(path).status_code == 404
            assert client.post(path).status_code == 404
        assert client.post("/__zy/admin/cluster/primary").status_code == 404
        data = client.get("/__zy/admin/overview").json()
        assert data["peer_sync"] == STANDALONE and data["vps_remote"] is None
        assert data["service_chain"]["waa_signer"]["status"] == "unknown"
        assert data["service_chain"]["gateway"]["online"] is True


@pytest.mark.parametrize("status", ["ipc_healthy", "mock_disabled", "binary_missing", "daemon_down",
                                     "timeout", "malformed", "unauthorized"])
def test_overview_service_chain_and_admin_gets_never_write(store, monkeypatch, status):
    calls = []
    signer = {"status": status, "detail": "IPC diagnostic"}

    def upstream(request):
        path = request.url.path
        calls.append(path)
        assert request.method == "GET"
        if path == "/stats":
            assert request.headers["authorization"] == "Bearer offline"
            if status == "timeout":
                raise httpx.ReadTimeout("offline")
            if status == "unauthorized":
                return httpx.Response(401, json={"waa_signer": signer})
            if status == "malformed":
                return httpx.Response(200, json={"waa_signer": []})
            return httpx.Response(200, json={"waa_signer": dict(signer, private="hidden")})
        if path == "/rotation/matrix":
            return httpx.Response(200, json={"accounts": [], "pool_totals": {ACTIVE: {"limit": 10}}})
        assert path in ("/health", "/version")
        return httpx.Response(200, json={"version": "test"})

    def forbidden(*args, **kwargs):
        pytest.fail("GET must not initiate maintenance, matrix synchronization or sampling")

    for name in ("tick_lottery_and_audits", "record_vps_metrics_sample", "sync_upstream_pool_totals"):
        monkeypatch.setattr(store, name, forbidden)
    monkeypatch.setattr(routes.vps_monitor, "_proc_running", lambda _: True)
    monkeypatch.setattr(routes.vps_monitor, "get_vps_metrics", lambda: {"cpu_percent": 10})
    monkeypatch.setattr(routes.mihomo_mgr, "mihomo_controller_url", lambda: "http://mihomo.invalid")
    transport = httpx.MockTransport(upstream)
    upstream_client = httpx.AsyncClient(transport=transport)
    try:
        with TestClient(build_app(upstream_client)) as client:
            writes = read_only(store, monkeypatch)
            response = client.get("/__zy/admin/overview")
            assert response.status_code == 200
            data = response.json()
            assert data["peer_sync"] == STANDALONE and data["vps_remote"] is None
            assert [node["node_id"] for node in data["nodes"]] == [NODE]
            assert data["vps"]["cpu_percent"] == 10 and ACTIVE in data["matrix"]["pool_totals"]
            assert calls.count("/stats") == 1
            chain = data["service_chain"]
            assert set(chain) == {"cloudflared", "gateway", "aistudio_api", "waa_signer", "mihomo"}
            for name in ("cloudflared", "gateway", "aistudio_api", "mihomo"):
                assert chain[name]["online"] is True
            assert chain["mihomo"]["egress_gate"]["effective_ok"] is False
            if status in ("timeout", "malformed", "unauthorized"):
                assert chain["waa_signer"]["status"] == "unknown" and chain["waa_signer"]["detail"]
            else:
                assert chain["waa_signer"] == signer
            assert client.get("/__zy/admin/vps/history").status_code == 200
            assert client.get("/__zy/admin/layout-prefs").status_code == 200
            assert not writes and not store.peer.local_services
    finally:
        asyncio.run(upstream_client.aclose())


def test_admin_settings_normalizes_maintenance_closed_and_rejects_malformed(store):
    with TestClient(build_app(None)) as client:
        for payload, expected_closed, expected_raw in (
            (True, True, "1"),
            (False, False, "0"),
            (1, True, "1"),
            (0, False, "0"),
            ("1", True, "1"),
            ("0", False, "0"),
        ):
            res = client.post("/__zy/admin/settings", json={"site_maintenance_closed": payload})
            assert res.status_code == 200, (payload, res.text)
            assert store.is_maintenance_closed() is expected_closed
            assert store.get_setting("site_maintenance_closed") == expected_raw

        assert client.post("/__zy/admin/settings", json={"site_maintenance_closed": True}).status_code == 200
        assert store.is_maintenance_closed() is True
        for bad in ("false", "true", " 0 ", "0 ", "", 2, -1, 1.0, {}, ["0"]):
            res = client.post("/__zy/admin/settings", json={"site_maintenance_closed": bad})
            assert res.status_code == 400, (bad, res.text)
            assert store.is_maintenance_closed() is True
            assert store.get_setting("site_maintenance_closed") == "1"
