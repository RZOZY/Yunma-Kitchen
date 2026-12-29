"""V2.6.2 Discord pre-blacklist and browser-bound OAuth regression tests."""
import asyncio
import hashlib
import re
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.responses import Response
from fastapi.testclient import TestClient

from zy import admin_auth, db, discord_auth as auth, routes
from zy._db.standing import PreBlacklistError
from zy._routes import admin_core, portal
from zy._routes.context import RouteContext
from zy.db import ZyStore
from zy.identity import member_token


DID = "123456789012345678"
OTHER = "987654321098765432"
ADMIN = "456789012345678901"
MESSAGE = "该账号已被列入站点禁入名单，拒绝进入站点"
ADMIN_PATH = "/__zy/admin/pre-blacklist"
LOGIN = "/auth/discord/login"
CALLBACK = "/auth/discord/callback"
SESSION = auth.PORTAL_COOKIE_NAME


def settings(store, **values):
    with closing(store._connect()) as conn, conn:
        conn.executemany("INSERT OR REPLACE INTO system_settings(key,value,updated_at) VALUES(?,?,?)",
                         [(k, v, time.time()) for k, v in values.items()])


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "_portal_secret", lambda: b"portal-test" * 4)
    db = ZyStore(tmp_path / "local.db")
    settings(db, admin_discord_id=ADMIN, discord_client_id="client", discord_client_secret="secret")
    monkeypatch.setattr(db.peer, "schedule_notify", Mock())
    return db


def issue(store, did=DID, name="alice", **kwargs):
    return store.issue_or_get_discord_key(discord_id=did, username=name, **kwargs)


def test_schema_and_identifiers(store):
    with closing(store._connect()) as conn, conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("""INSERT INTO discord_pre_blacklist(entry_uid,username_norm,discord_id)
                VALUES('empty','alice','')""")
        indexes = {r["name"] for r in conn.execute("PRAGMA index_list(discord_pre_blacklist)")
                   if r["partial"] and r["unique"]}
        assert indexes == {"idx_pre_bl_did"}
    issue(store, DID, OTHER)
    issue(store, OTHER, "Mixed.Name")
    result = store.add_pre_blacklist_entries(
        [f"@{OTHER}   MiXeD.Name\t{'1'*15}，{'2'*22}", f"{DID},\n{OTHER}"], "test")
    assert result == {"added": 4, "merged": 2, "evicted": 2}
    assert {r["discord_id"]: r["username_norm"] for r in store.list_pre_blacklist()} == {
        DID: OTHER, OTHER: "mixed.name", "1"*15: "", "2"*22: ""}
    for bad in ("", "a", "@@alice", "a" * 33, "bad name", "1"*14, "2"*23, ["name", 42], None):
        with pytest.raises(ValueError):
            store.add_pre_blacklist_entries(bad, "")
    assert len(store.list_pre_blacklist()) == 4


def test_migration_discards_legacy_handles_and_preserves_ids(tmp_path):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE discord_pre_blacklist (
                entry_uid TEXT PRIMARY KEY, username_norm TEXT NOT NULL DEFAULT '',
                discord_id TEXT NOT NULL DEFAULT '', reason TEXT, hit_count INTEGER, last_hit_at REAL,
                locked_at REAL, created_at REAL, updated_at REAL, CHECK(username_norm!='' OR discord_id!=''));
            CREATE UNIQUE INDEX idx_pre_bl_unlocked_uname ON discord_pre_blacklist(username_norm)
                WHERE username_norm != '' AND discord_id = '';
            CREATE UNIQUE INDEX idx_pre_bl_did ON discord_pre_blacklist(discord_id) WHERE discord_id != '';
            INSERT INTO discord_pre_blacklist(entry_uid,username_norm) VALUES('discard','alice');
        """)
        saved = ("keep", "alice", DID, "history", 4, 12, 10, 9, 13)
        conn.execute("INSERT INTO discord_pre_blacklist VALUES(?,?,?,?,?,?,?,?,?)", saved)
    for _ in range(2):
        db = ZyStore(path)
        with closing(db._connect()) as conn:
            assert [tuple(r) for r in conn.execute("SELECT * FROM discord_pre_blacklist")] == [saved]
            indexes = {r["name"] for r in conn.execute("PRAGMA index_list(discord_pre_blacklist)")}
            assert "idx_pre_bl_did" in indexes and "idx_pre_bl_unlocked_uname" not in indexes
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("""INSERT INTO discord_pre_blacklist(entry_uid,username_norm,discord_id)
                    VALUES('pending','alice','')""")


def test_unknown_handle_rejected_atomically(browser, store):
    client, _ = browser
    user, key = issue(store)
    for name in ("@stranger", "stranger", "@" + OTHER):
        resp = client.post(ADMIN_PATH, json={"targets": [DID, name]})
        assert resp.status_code == 400
        assert resp.json()["detail"] == (
            "该 @用户名 尚未在本站建档；为防止改名绕过或重名误封，请在 Discord 开启「开发者模式」后右键复制其 17~20 位纯数字用户 ID 录入")
    assert not store.list_pre_blacklist()
    assert store.get_discord_key(DID)["key_id"] == key["key_id"]
    assert store.get_discord_user(DID)["session_ver"] == user["session_ver"]
    store.peer.schedule_notify.assert_not_called()


def test_numeric_id_rename_reuse_and_remove(store):
    store.add_pre_blacklist_entries(DID, "reason")
    entry, = store.list_pre_blacklist()
    assert entry["discord_id"] == DID and entry["locked_at"] and not entry["username_norm"]
    assert store.check_and_lock_pre_blacklist(DID, "ALICE")
    assert store.check_and_lock_pre_blacklist(DID, "renamed", authoritative_username=True)
    assert not store.check_and_lock_pre_blacklist(OTHER, "alice")
    assert not store.check_and_lock_pre_blacklist(OTHER, "renamed")
    row, = store.list_pre_blacklist()
    assert row["username_norm"] == "renamed" and row["discord_id"] == DID
    assert row["hit_count"] == 2 and 0 < row["locked_at"] <= row["last_hit_at"]
    assert store.remove_pre_blacklist_entry(entry["entry_uid"])
    assert not store.check_and_lock_pre_blacklist(DID, "renamed")
    assert store.peer.schedule_notify.call_count == 4
    with closing(store._connect()) as conn:
        assert [r[0] for r in conn.execute("SELECT action FROM pre_blacklist_events ORDER BY id")] == [
            "add", "hit", "hit", "remove"]
        assert not conn.execute("SELECT * FROM penalty_events").fetchall()


def test_ledger_only_target_is_bound_and_ambiguous_batch_rolls_back(browser, store):
    client, _ = browser
    with closing(store._connect()) as conn, conn:
        conn.execute("INSERT INTO user_standing_ledger(discord_id,username) VALUES(?, 'Past.Name')", (DID,))
    assert store.add_pre_blacklist_entries("@past.name", "history")["evicted"] == 0
    assert store.add_pre_blacklist_entries(member_token(DID), "by reference")["merged"] == 1
    assert store.list_pre_blacklist()[0]["discord_id"] == DID
    issue(store, OTHER, "past.name")
    denied = client.post(ADMIN_PATH, json={"targets": [OTHER, "@past.name"]})
    assert denied.status_code == 400
    assert denied.json()["detail"] == "用户名匹配多个历史账号，请指定 member_ref 或纯数字 Discord ID"
    assert len(store.list_pre_blacklist()) == 1
    assert store.get_discord_key(OTHER)


def test_admin_and_ambiguous_history(store):
    issue(store, ADMIN, "boss")
    for target in ("@Boss", ADMIN, member_token(ADMIN)):
        with pytest.raises(ValueError, match="不能将当前站点管理员账号加入预设禁入名单"):
            store.add_pre_blacklist_entries([DID, target], "")
    assert not store.list_pre_blacklist()
    issue(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("INSERT INTO user_standing_ledger(discord_id,username) VALUES(?, 'Alice')", (OTHER,))
    with pytest.raises(ValueError, match="member_ref"):
        store.add_pre_blacklist_entries("@alice", "")
    store.add_pre_blacklist_entries(member_token(DID), "")
    assert store.list_pre_blacklist()[0]["discord_id"] == DID


def test_eviction_preserves_standing_appeals_and_refunds_once(store):
    user, key = issue(store)
    store.grant_direct_ticket(DID, "test-model", 20, duration_minutes=10)
    with closing(store._connect()) as conn, conn:
        conn.execute("""UPDATE quota_grants SET used_valid=3, returned_quota=2, returned_eligible=1,
                        reclaimed_quota=4, orphaned_locked_quota=1""")
        conn.execute("""INSERT INTO lottery_applications
            (pt_date,window_idx,discord_id,bucket_id,requested_quota) VALUES('2030-01-01',4,?,'test-model',3)""",
            (DID,))
        conn.execute("UPDATE discord_users SET is_banned=1,ban_reason='original',ban_expires_at=?", (time.time()+600,))
        conn.execute("UPDATE user_standing_ledger SET penalty_stacks=4")
        conn.execute("INSERT INTO penalty_appeals(discord_id,user_reason,appeal_type) VALUES(?,'appeal','ban')",
                     (DID,))
    assert store.add_pre_blacklist_entries("@alice", "test")["evicted"] == 1
    assert store.add_pre_blacklist_entries(DID, "repeat") == {"added": 0, "merged": 1, "evicted": 0}
    assert store.check_non_gen_key_access(key)[:4] == (False, 403, "user_blacklisted", MESSAGE)
    assert not store.get_discord_key(DID)
    assert store.invalid_key_error(key["key_value"]) == ("user_blacklisted", MESSAGE)
    assert store.acquire_quota_slot(key["key_value"], "test-model").error_type == "user_blacklisted"
    assert store.get_discord_user(DID)["session_ver"] == user["session_ver"] + 1
    assert store.get_standing(DID)["penalty_stacks"] == 4
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("""SELECT status,audit_status,returned_quota,returned_eligible
            FROM quota_grants""").fetchone()) == ("released", "exempt_returned", 12, 11)
        assert conn.execute("SELECT status FROM lottery_applications").fetchone()[0] == "cancelled"
        assert conn.execute("SELECT status FROM penalty_appeals").fetchone()[0] == "pending"
        tombstones = {tuple(r) for r in conn.execute("SELECT entity_type,entity_key FROM peer_tombstones")}
        assert {("api_key", key["key_id"]), ("lottery_app", "2030-01-01:4:" + DID)} <= tombstones
    store.remove_pre_blacklist_entry(store.list_pre_blacklist()[0]["entry_uid"])
    assert store.get_discord_user(DID)["ban_reason"] == "original"


def test_initial_block_without_key_then_repeat(store):
    user, _ = issue(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("DELETE FROM api_keys")
    store.add_pre_blacklist_entries(DID, "first")
    store.check_and_lock_pre_blacklist(DID, "alice")
    assert store.get_discord_user(DID)["session_ver"] == user["session_ver"] + 1


def test_duplicate_identifiers_merge_by_id_and_preserve_last_seen_name(store):
    issue(store)
    store.add_pre_blacklist_entries("@alice", "first")
    entry, = store.list_pre_blacklist()
    assert store.check_and_lock_pre_blacklist(DID, "renamed", authoritative_username=True)
    assert store.add_pre_blacklist_entries([DID, member_token(DID)], "updated")["merged"] == 2
    assert store.check_and_lock_pre_blacklist(DID)
    row, = store.list_pre_blacklist()
    assert row["entry_uid"] == entry["entry_uid"] and row["locked_at"] == entry["locked_at"]
    assert row["hit_count"] == 2 and row["reason"] == "updated" and row["username_norm"] == "renamed"


def test_transaction_guards(store, monkeypatch):
    issue(store)
    store.add_pre_blacklist_entries(DID, "")
    monkeypatch.setattr(store, "tick_lottery_and_audits", Mock())
    bucket = next(b for b in store.list_buckets() if b["enabled"])
    for action in (lambda: issue(store), lambda: issue(store, activate_lease=False),
                   lambda: store.rotate_discord_key(DID), lambda: store.destroy_discord_key(DID),
                   lambda: store.grant_direct_ticket(DID, "test-model", 5),
                   lambda: store.submit_or_update_lottery_application(DID, bucket["id"], bucket["min_claim"])):
        with pytest.raises(PreBlacklistError, match=MESSAGE):
            action()


def test_acquire_race_and_late_orphaned_lease(store, monkeypatch):
    _, key = issue(store)
    store.grant_direct_ticket(DID, "test-model", 10, duration_minutes=10)
    decision = store.acquire_quota_slot(key["key_value"], "test-model")
    assert decision.allowed
    # Add between policy resolution and the quota writer transaction.
    monkeypatch.setattr(store, "tick_lottery_and_audits", lambda **kw: store.add_pre_blacklist_entries(DID, ""))
    denied = store.acquire_quota_slot(key["key_value"], "test-model")
    assert (denied.status_code, denied.error_type) == (403, "user_blacklisted")
    with closing(store._connect()) as conn:
        lease, = conn.execute("SELECT * FROM quota_grant_leases WHERE state='reserved'").fetchall()
    store.settle_lease(lease["lease_id"], "orphaned_locked")
    with closing(store._connect()) as conn:
        row = conn.execute("SELECT * FROM quota_grants").fetchone()
        assert row["orphaned_locked_quota"] == lease["reserve_cost"] > 0
        assert row["returned_quota"] == row["returned_eligible"] == 10 - lease["reserve_cost"]


def test_two_writers_cannot_block_another_id_with_the_same_name(store):
    other = ZyStore(store.db_path)
    store.add_pre_blacklist_entries(DID, "")
    barrier = Barrier(2)

    def lock(db, did):
        barrier.wait(timeout=5)
        return db.check_and_lock_pre_blacklist(did, "alice")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lock, [store, other], [DID, OTHER]))
    assert results == [True, False]
    row, = store.list_pre_blacklist()
    assert row["discord_id"] == DID and row["hit_count"] == 1


def snapshot(store):
    with closing(store._connect()) as conn:
        return {table: [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
                for table in ("discord_pre_blacklist", "peer_tombstones")}


def test_peer_conflicts_converge_and_tombstones_win(store, tmp_path):
    peer = ZyStore(tmp_path / "peer.db")
    for db, uid, hits in ((store, "z", 5), (peer, "a", 2)):
        db.add_pre_blacklist_entries(DID, "")
        with closing(db._connect()) as conn, conn:
            conn.execute("""UPDATE discord_pre_blacklist SET entry_uid=?, hit_count=?, last_hit_at=?,
                         updated_at=?""", (uid, hits, 10 - hits, hits))
    a, b = snapshot(store), snapshot(peer)
    store.peer.merge(b)
    peer.peer.merge(a)
    for db in (store, peer):
        row, = db.list_pre_blacklist()
        assert (row["entry_uid"], row["hit_count"], row["last_hit_at"], row["updated_at"]) == ("a", 5, 8, 5)
        tombstones = snapshot(db)["peer_tombstones"]
        assert ("pre_blacklist", "z") in {(r["entity_type"], r["entity_key"]) for r in tombstones}
    stale = snapshot(store)
    store.remove_pre_blacklist_entry("a")
    peer.peer.merge(snapshot(store))
    peer.peer.merge(stale)
    assert not peer.list_pre_blacklist()


def test_peer_cannot_reassign_locked_entry_to_new_holder(store):
    store.add_pre_blacklist_entries(DID, "")
    assert store.check_and_lock_pre_blacklist(DID, "alice")
    incoming = snapshot(store)
    incoming["discord_pre_blacklist"][0].update(discord_id=OTHER, locked_at=1, updated_at=time.time() + 60)
    store.peer.merge(incoming)
    assert not store.check_and_lock_pre_blacklist(OTHER, "alice")
    assert store.check_and_lock_pre_blacklist(DID, "renamed", authoritative_username=True)


def test_peer_lock_beats_newer_pending_and_replayed_keys(store, tmp_path):
    peer = ZyStore(tmp_path / "peer.db")
    peer.add_pre_blacklist_entries(DID, "")
    peer.check_and_lock_pre_blacklist(DID, "alice")
    pending = snapshot(peer)
    pending["discord_pre_blacklist"][0]["discord_id"] = ""
    user, key = issue(store)
    with closing(store._connect()) as conn:
        stale_key = dict(conn.execute("SELECT * FROM api_keys").fetchone())
    store.peer.merge(snapshot(peer))
    pending["discord_pre_blacklist"][0]["updated_at"] += 60
    store.peer.merge(pending)
    assert store.list_pre_blacklist()[0]["discord_id"] == DID
    assert not store.get_discord_key(DID)
    assert store.invalid_key_error(key["key_value"])[0] == "user_blacklisted"
    assert store.get_discord_user(DID)["session_ver"] == user["session_ver"] + 1
    store.peer.merge({"api_keys": [stale_key]})
    assert not store.get_discord_key(DID)
    assert store.get_discord_user(DID)["session_ver"] == user["session_ver"] + 1
    assert not store.check_and_lock_pre_blacklist(OTHER, "alice")


@pytest.fixture
def browser(store, monkeypatch):
    monkeypatch.setattr(routes, "get_store", lambda: store)
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    limiter = Mock()
    limiter.check_and_hit.return_value = (True, 10, 0)
    monkeypatch.setattr(auth, "LOGIN_IP_LIMITER", limiter)
    deps = RouteContext(
        get_http_client=Mock(return_value=None), authorize_admin=Mock(return_value=None), admin_cookie_ok=lambda req: True,
        get_admin_csrf=lambda req: "csrf", get_upstream_url=lambda: "", get_upstream_admin_token=lambda: "",
        is_https_request=lambda req: False, is_admin_host=lambda req: True, is_admin_entry=lambda req: True,
        require_stepup=lambda req: None, admin_oauth_callback=AsyncMock(), get_client_ip=None, get_quick_url=None,
    )
    router = APIRouter()
    portal.register_routes(router, deps)
    admin_core.register_routes(router, deps)
    app = FastAPI()
    try:
        from gateway import gateway as _gw
        from gateway._gw import edge_check as _edge_check
    except ModuleNotFoundError:
        import gateway as _gw
        from _gw import edge_check as _edge_check
    _ = _gw
    app.add_middleware(_edge_check.PublicDomainGuard)
    admin_auth.AdminAuth(SimpleNamespace(
        app=app, _admin_secret=lambda: b"test-admin-secret", _host_of=lambda req: req.url.hostname,
        _is_https_request=deps.is_https_request,
    ))
    app.include_router(router)
    with TestClient(app, base_url="http://localhost", follow_redirects=False) as client:
        client.cookies.set("zy_browser_id", secrets.token_urlsafe(32), domain="localhost.local")
        yield client, deps


def test_admin_routes_authorize_validate_and_mask(browser, store):
    client, deps = browser
    deps.authorize_admin.return_value = Response(status_code=403)
    assert client.get(ADMIN_PATH).status_code == 403
    assert client.post(ADMIN_PATH, json={"targets": DID}).status_code == 403
    assert client.delete(ADMIN_PATH + "/fake").status_code == 403
    deps.authorize_admin.return_value = None
    issue(store, ADMIN, "boss")
    issue(store, global_name=f"Test {OTHER}")
    for target in (ADMIN, "@Boss", member_token(ADMIN)):
        resp = client.post(ADMIN_PATH, json={"targets": target})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "不能将当前站点管理员账号加入预设禁入名单"
    resp = client.post(ADMIN_PATH, json={"targets": ["@alice", OTHER], "reason": "see " + DID})
    assert not re.search(r"\d{15,22}", resp.text)
    assert not store.get_discord_key(DID)
    post_data = resp.json()
    assert post_data["ok"] is True
    assert post_data["added"] == 2 and post_data["updated"] == 0 and post_data["evicted"] == 1
    assert post_data["total_processed"] == 2 and len(post_data["items"]) == 2
    resp = client.get(ADMIN_PATH)
    assert not re.search(r"\d{15,22}", resp.text)
    items = resp.json()["items"]
    assert len(items) == 2 and all("discord_id" not in r for r in items)
    assert all(r["id_locked"] is True for r in items)
    unknown, = [r for r in items if not r["username_norm"]]
    assert unknown["handle"] == unknown["member_ref"] == member_token(OTHER)
    locked, = [r for r in items if r["username_norm"]]
    assert locked["member_ref"] == member_token(DID) and locked["handle"] == "@alice"
    assert locked["id"] == locked["entry_uid"] and locked["reason"] == "see ***"
    del_res = client.delete(ADMIN_PATH + "/" + locked["id"]).json()
    assert del_res == {"ok": True, "deleted": True, "entry_uid": locked["id"], "message": "已移除预设禁入规则"}
    assert client.delete(ADMIN_PATH + "/" + locked["id"]).status_code == 404
    assert store.peer.schedule_notify.call_count == 2


def test_legacy_numeric_entry_uid_and_handle_stay_private_on_list_and_delete(browser, store):
    client, _ = browser
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO discord_pre_blacklist(entry_uid,discord_id,username_norm,reason)
            VALUES(?,?,?,?)""", (DID, DID, OTHER, f"legacy {DID}"))
    response = client.get(ADMIN_PATH)
    assert not re.search(r"\d{15,22}", response.text)
    item, = response.json()["items"]
    deleted = client.delete(ADMIN_PATH + "/" + item["entry_uid"])
    assert deleted.status_code == 200 and not re.search(r"\d{15,22}", deleted.text)
    assert not store.list_pre_blacklist()


def cookie_deleted(response, name=SESSION):
    return any(s.startswith(name + "=") and "Max-Age=0" in s and "Path=/" in s
               for s in response.headers.get_list("set-cookie"))


def test_login_prefetch_rate_limit_config_and_logout(browser, store):
    client, _ = browser
    root = client.get("/")
    assert root.status_code == 302 and root.headers["cache-control"] == "no-store"
    resp = client.get(LOGIN, headers={"sec-purpose": "prefetch;prerender"})
    assert resp.status_code == 204 and not resp.headers.get("set-cookie")
    auth.LOGIN_IP_LIMITER.check_and_hit.assert_not_called()
    auth.LOGIN_IP_LIMITER.check_and_hit.return_value = (False, 0, 5)
    resp = client.get(LOGIN)
    assert "reason=rate_limited" in resp.headers["location"] and not cookie_deleted(resp)
    assert resp.headers["cache-control"] == "no-store"
    auth.LOGIN_IP_LIMITER.check_and_hit.return_value = (True, 1, 0)
    settings(store, discord_client_id="")
    resp = client.get(LOGIN)
    assert "reason=discord_not_configured" in resp.headers["location"] and cookie_deleted(resp)

    path = "/auth/discord/logout"
    for name in (SESSION, "zy_portal_admin_lease"):
        client.cookies.set(name, "existing", domain="localhost.local")
    for method, origin, status in (("GET", "http://localhost", 404), ("POST", "https://other.test", 403)):
        response = client.request(method, path, headers={"origin": origin})
        assert response.status_code == status
        assert not response.headers.get_list("set-cookie")
        assert client.cookies[SESSION] == client.cookies["zy_portal_admin_lease"] == "existing"
    response = client.post(path, headers={"origin": "http://localhost", "accept": "application/json"})
    assert response.status_code == 200 and response.json()["ok"]
    for name in (SESSION, "zy_portal_admin_lease"):
        assert cookie_deleted(response, name) and name not in client.cookies


def bridge_ticket(store, browser_id):
    lease = store.create_admin_unlock_lease(
        int(store.get_setting("admin_sessions_ver")), discord_id=DID,
        browser_bind_hash=admin_auth.token_hash(browser_id), source="test",
    )
    return auth.issue_portal_bridge_ticket(DID, direction="admin_to_portal", lease=lease, target="lottery")


def login(client):
    resp = client.get(LOGIN)
    return login_binding(resp)


def login_binding(resp):
    assert resp.status_code == 302 and cookie_deleted(resp)
    assert resp.headers["cache-control"] == "no-store"
    state = parse_qs(urlsplit(resp.headers["location"]).query)["state"][0]
    return state, "zy_oauth_" + hashlib.sha256(state.encode()).hexdigest()[:16]


def assert_discarded_callback(resp, cookie):
    assert resp.status_code == 302 and resp.headers["location"] == "/portal"
    assert len(resp.headers.get_list("set-cookie")) == 1
    assert cookie_deleted(resp, cookie)


def test_oauth_metadata_is_signed_and_scoped_to_browser(store, monkeypatch):
    clock = Mock()
    clock.time.return_value = time.time()
    monkeypatch.setattr(auth, "time", clock)
    first = auth.issue_oauth_state(ctx_hash="browser-a")
    second = auth.issue_oauth_state(ctx_hash="browser-a")
    independent = auth.issue_oauth_state(ctx_hash="browser-b")
    _, _, issued, seq = auth.consume_oauth_state_with_meta(first, store=store)
    assert issued == clock.time.return_value
    assert seq < auth.latest_oauth_sequence("browser-a")
    assert auth.consume_oauth_state(first, store=store) == (False, "/portal")
    assert auth.consume_oauth_state(second, store=store) == (True, "/portal")
    assert auth.consume_oauth_state_with_meta(independent, store=store)[3] == auth.latest_oauth_sequence("browser-b")
    session = auth.issue_portal_session(DID, session_ver=8)
    assert auth.parse_portal_session_full(session) == (DID, 8)
    assert auth.parse_portal_session_iat(session) == issued
    for invalid in (None, session + "x", first, bridge_ticket(store, secrets.token_urlsafe(32)),
                    auth.issue_portal_session(DID, ttl_seconds=-1)):
        assert auth.parse_portal_session_iat(invalid) == 0


@pytest.mark.parametrize("params", [{"error": "access_denied"}, {"code": "late"}])
def test_newer_signed_session_supersedes_callback_without_second_oauth_login(browser, monkeypatch, params):
    client, deps = browser
    clock = Mock()
    clock.time.return_value = time.time()
    monkeypatch.setattr(auth, "time", clock)
    state, cookie = login(client)
    clock.time.return_value += 1
    newer = auth.issue_portal_session(OTHER)
    client.cookies.set(SESSION, newer, domain="localhost.local")
    deps.get_http_client.return_value = object()
    exchange = AsyncMock(return_value=auth.OAuthOutcome(True, "ok", "", user={"discord_id": DID}))
    monkeypatch.setattr(auth, "complete_discord_oauth_detailed", exchange)
    resp = client.get(CALLBACK, params={"state": state, **params})
    assert_discarded_callback(resp, cookie)
    assert client.cookies[SESSION] == newer
    exchange.assert_not_awaited()
    replay = client.get(CALLBACK, params={"state": state, **params})
    assert "invalid_oauth_state" in replay.headers["location"] and not replay.headers.get("set-cookie")
    assert replay.headers["cache-control"] == "no-store"


def test_second_login_supersedes_first_even_before_session_is_issued(browser, monkeypatch):
    client, deps = browser
    old, binding = login(client)
    fresh, fresh_binding = login(client)
    deps.get_http_client.return_value = object()
    exchange = AsyncMock(return_value=auth.OAuthOutcome(True, "ok", "", user={"discord_id": OTHER}))
    monkeypatch.setattr(auth, "complete_discord_oauth_detailed", exchange)
    resp = client.get(CALLBACK, params={"state": old, "code": "first"})
    assert_discarded_callback(resp, binding)
    exchange.assert_not_awaited()
    assert fresh_binding in client.cookies and SESSION not in client.cookies
    client.get(CALLBACK, params={"state": fresh, "code": "second"})
    assert auth.parse_portal_session(client.cookies[SESSION]) == OTHER


@pytest.mark.parametrize("late_success", [False, True])
def test_inflight_callback_cannot_clear_or_replace_newer_login(browser, monkeypatch, late_success):
    sync_client, deps = browser
    deps.get_http_client.return_value = object()
    # Force identical timestamps so only the per-context sequence can order the two requests.
    clock = Mock()
    clock.time.return_value = time.time()
    monkeypatch.setattr(auth, "time", clock)

    async def exercise():
        waiting, resume = asyncio.Event(), asyncio.Event()

        async def exchange(*, code, **kwargs):
            if code == "first":
                waiting.set()
                await resume.wait()
                if not late_success:
                    return auth.OAuthOutcome(False, "user_blacklisted", MESSAGE)
                return auth.OAuthOutcome(True, "ok", "", user={"discord_id": DID})
            return auth.OAuthOutcome(True, "ok", "", user={"discord_id": OTHER})

        monkeypatch.setattr(auth, "complete_discord_oauth_detailed", exchange)
        transport = httpx.ASGITransport(app=sync_client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            first, binding = login_binding(await client.get(LOGIN))
            late = asyncio.create_task(client.get(CALLBACK, params={"state": first, "code": "first"}))
            await asyncio.wait_for(waiting.wait(), timeout=3)
            second, _ = login_binding(await client.get(LOGIN))
            await client.get(CALLBACK, params={"state": second, "code": "second"})
            newer = client.cookies[SESSION]
            assert auth.parse_portal_session(newer) == OTHER
            resume.set()
            assert_discarded_callback(await asyncio.wait_for(late, timeout=3), binding)
            assert client.cookies[SESSION] == newer

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["oauth_cancelled", "discord_api_error", "user_blacklisted", "missing_user"])
def test_bound_failures_clear_both_cookies_and_replay_spares_new_session(browser, monkeypatch, failure):
    client, deps = browser
    state, cookie = login(client)
    params = {"state": state, "error": "access_denied"} if failure == "oauth_cancelled" else {
        "state": state, "code": "test"}
    if failure in ("user_blacklisted", "missing_user"):
        deps.get_http_client.return_value = object()
        monkeypatch.setattr(auth, "complete_discord_oauth_detailed",
                            AsyncMock(return_value=auth.OAuthOutcome(failure == "missing_user", failure, MESSAGE)))
    client.cookies.set(SESSION, "old", domain="localhost.local")
    resp = client.get(CALLBACK, params=params, headers={"purpose": "prefetch"})
    assert resp.status_code == 204 and not resp.headers.get("set-cookie")
    resp = client.get(CALLBACK, params=params)
    assert "reason=" + failure in resp.headers["location"]
    assert cookie_deleted(resp) and cookie_deleted(resp, cookie)
    assert SESSION not in client.cookies and cookie not in client.cookies
    assert "zy_oauth_ctx" in client.cookies
    client.cookies.set(SESSION, "new", domain="localhost.local")
    replay = client.get(CALLBACK, params=params)
    assert "invalid_oauth_state" in replay.headers["location"]
    assert not cookie_deleted(replay) and client.cookies[SESSION] == "new"


def test_unbound_expired_and_forged_callbacks_do_not_clear(browser):
    client, _ = browser
    state, cookie = login(client)
    ctx = client.cookies["zy_oauth_ctx"]
    client.cookies.clear()
    for bad in (state, state + "forged", auth.issue_oauth_state(ttl_seconds=-5)):
        if bad != state:
            digest = hashlib.sha256(bad.encode()).hexdigest()
            client.cookies.set("zy_oauth_" + digest[:16], digest)
        for params in ({"code": "bad"}, {"error": "denied"}):
            resp = client.get(CALLBACK, params={"state": bad, **params})
            assert "invalid_oauth_state" in resp.headers["location"]
            assert not cookie_deleted(resp)
    # The unbound requests did not consume the valid nonce. Context alone binds the browser.
    client.cookies.set("zy_oauth_ctx", ctx)
    resp = client.get(CALLBACK, params={"state": state, "error": "denied"})
    assert cookie_deleted(resp) and cookie_deleted(resp, cookie)


def test_success_replaces_session_and_admin_callback_is_separate(browser, monkeypatch, store):
    client, deps = browser
    deps.admin_oauth_callback.return_value = Response(status_code=202)
    assert client.get(CALLBACK, params={"state": "admin.test"}).status_code == 202
    deps.admin_oauth_callback.assert_awaited_once()
    user, _ = issue(store)
    deps.get_http_client.return_value = object()
    monkeypatch.setattr(auth, "complete_discord_oauth_detailed",
                        AsyncMock(return_value=auth.OAuthOutcome(True, "ok", "", user=user)))
    client.cookies.set(SESSION, auth.issue_portal_session(ADMIN), domain="localhost.local")
    state, cookie = login(client)
    assert SESSION not in client.cookies
    client.cookies.delete("zy_oauth_ctx")
    resp = client.get(CALLBACK, params={"state": state, "code": "test"})
    assert "login=success" in resp.headers["location"]
    assert cookie_deleted(resp, cookie) and not cookie_deleted(resp)
    assert auth.parse_portal_session(client.cookies[SESSION]) == DID
    assert not cookie_deleted(client.get(CALLBACK, params={"state": state, "error": "cancel"}))


@pytest.mark.parametrize("has_user", [False, True])
def test_portal_denial_precedes_missing_user_stale_version_and_ban(browser, store, has_user):
    client, _ = browser
    if has_user:
        issue(store)
        with closing(store._connect()) as conn, conn:
            conn.execute("UPDATE discord_users SET is_banned=1,ban_expires_at=?", (time.time()+600,))
    store.add_pre_blacklist_entries(DID, "")
    client.cookies.set(SESSION, auth.issue_portal_session(DID), domain="localhost.local")
    resp = client.get("/api/portal/me")
    assert resp.status_code == 401 and cookie_deleted(resp)
    assert resp.json()["reason"] == "user_blacklisted" and resp.json()["message"] == MESSAGE
    if has_user:
        store.remove_pre_blacklist_entry(store.list_pre_blacklist()[0]["entry_uid"])
        version = store.get_discord_user(DID)["session_ver"]
        client.cookies.set(SESSION, auth.issue_portal_session(DID, session_ver=version), domain="localhost.local")
        assert client.get("/api/portal/me").json()["user_state"] == "banned"


def oauth(store, did=DID, name="alice"):
    client = Mock()
    client.post = AsyncMock(return_value=httpx.Response(200, json={"access_token": "token"}))
    client.get = AsyncMock(return_value=httpx.Response(200, json={
        "id": did, "username": name, "avatar": "a" * 32}))
    return asyncio.run(auth.complete_discord_oauth_detailed(
        client=client, store=store, code="code", redirect_uri="http://localhost/callback"))


def test_oauth_rename_survives_stale_portal_and_key_checks(browser, store):
    client, _ = browser
    user, key = issue(store, name="old.name")
    store.add_pre_blacklist_entries("@old.name", "")
    assert oauth(store, DID, "New.Name") == auth.OAuthOutcome(False, "user_blacklisted", MESSAGE)
    assert store.list_pre_blacklist()[0]["username_norm"] == "new.name"
    client.cookies.set(SESSION, auth.issue_portal_session(DID, session_ver=user["session_ver"]),
                       domain="localhost.local")
    resp = client.get("/api/portal/me")
    assert resp.status_code == 401 and resp.json()["reason"] == "user_blacklisted"
    assert store.check_non_gen_key_access(key)[:4] == (False, 403, "user_blacklisted", MESSAGE)
    assert store.check_and_lock_pre_blacklist(DID, "old.name")
    row, = store.list_pre_blacklist()
    assert row["username_norm"] == "new.name" and row["hit_count"] == 4
    with closing(store._connect()) as conn:
        assert {r[0] for r in conn.execute(
            "SELECT username_norm FROM pre_blacklist_events WHERE action='hit'")} == {"new.name"}


def test_cached_name_only_fills_an_empty_handle(store):
    store.add_pre_blacklist_entries(DID)
    assert store.check_and_lock_pre_blacklist(DID, "Cached.Name")
    assert store.check_and_lock_pre_blacklist(DID, "older")
    assert store.check_and_lock_pre_blacklist(DID, "", authoritative_username=True)
    assert store.list_pre_blacklist()[0]["username_norm"] == "cached.name"


def test_oauth_blocks_before_avatar_or_membership_and_during_issue(store, monkeypatch):
    store.add_pre_blacklist_entries(DID, "")
    avatar = AsyncMock()
    monkeypatch.setattr(auth, "cache_discord_avatar", avatar)
    provider = Mock()
    monkeypatch.setattr(auth, "get_guild_auth_provider", provider)
    assert oauth(store) == auth.OAuthOutcome(False, "user_blacklisted", MESSAGE)
    avatar.assert_not_awaited()
    provider.assert_not_called()
    entry, = store.list_pre_blacklist()
    assert entry["hit_count"] == 1 and entry["discord_id"] == DID
    store.remove_pre_blacklist_entry(entry["entry_uid"])

    async def membership(**kwargs):
        store.add_pre_blacklist_entries(DID, "during membership")
        return auth.GuildAuthResult(True)

    provider.return_value.verify_membership = membership
    assert oauth(store) == auth.OAuthOutcome(False, "user_blacklisted", MESSAGE)
    assert not store.get_discord_user(DID) and not store.get_discord_key(DID)
    assert store.list_pre_blacklist()[0]["discord_id"] == DID


def test_unjoined_id_blocked_across_renames_and_reused_handle_allowed(browser, store, monkeypatch):
    client, _ = browser
    monkeypatch.setattr(auth, "cache_discord_avatar", AsyncMock())
    monkeypatch.setattr(auth, "get_guild_auth_provider",
                        lambda db: Mock(verify_membership=AsyncMock(return_value=auth.GuildAuthResult(True))))
    result = client.post(ADMIN_PATH, json={"targets": DID}).json()
    assert result["added"] == 1 and result["evicted"] == 0
    entry, = result["items"]
    assert entry["id_locked"] and entry["handle"] == member_token(DID)
    for count, name in enumerate(("Alice", "New.Name"), 1):
        assert oauth(store, DID, name) == auth.OAuthOutcome(False, "user_blacklisted", MESSAGE)
        assert not store.get_discord_user(DID) and not store.get_discord_key(DID)
        row, = store.list_pre_blacklist()
        assert row["discord_id"] == DID and row["username_norm"] == name.lower()
        assert row["hit_count"] == count and row["last_hit_at"] >= row["locked_at"]
        item, = client.get(ADMIN_PATH).json()["items"]
        assert item["member_ref"] == member_token(DID) and item["handle"] == "@" + name.lower()
        if count == 1:
            assert oauth(store, OTHER, "alice").ok
    assert oauth(store, OTHER, "alice").ok
    assert client.delete(ADMIN_PATH + "/" + entry["id"]).status_code == 200
    assert oauth(store, DID, "New.Name").ok


def test_existing_rule_does_not_lock_out_new_admin(browser, store, monkeypatch):
    client, _ = browser
    store.add_pre_blacklist_entries(DID, "")
    settings(store, admin_discord_id=DID)
    monkeypatch.setattr(auth, "cache_discord_avatar", AsyncMock())
    monkeypatch.setattr(auth, "get_guild_auth_provider",
                        lambda db: Mock(verify_membership=AsyncMock(return_value=auth.GuildAuthResult(True))))
    outcome = oauth(store)
    assert outcome.ok
    assert store.check_non_gen_key_access(outcome.key_row)[0]
    assert store.rotate_discord_key(DID)
    ticket = bridge_ticket(store, client.cookies["zy_browser_id"])
    unauth = client.get("/auth/portal-bridge", params={"ticket": ticket})
    assert unauth.status_code == 302 and unauth.headers["location"] == "/portal"
    assert SESSION not in client.cookies and not unauth.headers.get_list("set-cookie")
    client.cookies.set(SESSION, auth.issue_portal_session(DID, session_ver=int(outcome.user["session_ver"])),
                       domain="localhost.local")
    response = client.get("/auth/portal-bridge", params={"ticket": ticket})
    assert response.status_code == 302 and response.headers["location"] == "/portal#lottery"
    assert not response.headers.get_list("set-cookie")
    monkeypatch.setattr(store, "has_complete_upstream_caps", lambda: True)
    monkeypatch.setattr(admin_auth.AdminAuth, "domains",
                        lambda self, request: ("localhost", "", "http://localhost", ""))
    me = client.get("/api/portal/me")
    assert me.json()["user"]["is_admin"]
    assert me.json()["admin_terminal"]["admin_login_url"] == ""
    assert store.list_pre_blacklist()[0]["hit_count"] == 0


def test_peer_full_session_then_replay_does_not_bump_twice(store, tmp_path):
    other = ZyStore(tmp_path / "peer.db")
    user, key = issue(store)

    def account_snapshot():
        result = snapshot(store)
        with closing(store._connect()) as conn:
            for table in ("discord_users", "api_keys"):
                result[table] = [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
        return result

    original = account_snapshot()
    other.peer.merge(original)
    assert other.get_discord_key(DID)["key_id"] == key["key_id"]
    store.add_pre_blacklist_entries(DID, "")
    update = account_snapshot()
    for payload in [update, update, original]:
        other.peer.merge(payload)
        assert other.get_discord_user(DID)["session_ver"] == user["session_ver"] + 1
        assert other.invalid_key_error(key["key_value"]) == ("user_blacklisted", MESSAGE)
        assert not other.get_discord_key(DID)


def test_peer_ignores_legacy_handles_and_only_evicts_matching_id(store, tmp_path):
    other = ZyStore(tmp_path / "peer.db")
    user, key = issue(store)
    store.peer.merge({"discord_pre_blacklist": [
        {"entry_uid": "legacy", "username_norm": "alice", "discord_id": ""}]})
    assert not store.list_pre_blacklist()
    other.add_pre_blacklist_entries(OTHER, "peer")
    other.check_and_lock_pre_blacklist(OTHER, "alice")
    store.peer.merge(snapshot(other))
    assert store.get_discord_key(DID)["key_id"] == key["key_id"]
    assert store.get_discord_user(DID)["session_ver"] == user["session_ver"]
    other.add_pre_blacklist_entries(DID, "peer")
    other.check_and_lock_pre_blacklist(DID, "alice")
    for _ in range(2):
        store.peer.merge(snapshot(other))
        assert {r["discord_id"] for r in store.list_pre_blacklist()} == {DID, OTHER}
        assert not store.get_discord_key(DID)
        assert store.invalid_key_error(key["key_value"]) == ("user_blacklisted", MESSAGE)
        assert store.get_discord_user(DID)["session_ver"] == user["session_ver"] + 1


def test_key_access_checks_id_only_and_blocks_regeneration(store):
    _, key = issue(store)
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO discord_pre_blacklist(entry_uid,username_norm,discord_id)
            VALUES('other','alice',?)""", (OTHER,))
        assert not store.is_pre_blacklisted_locked(conn, DID, "alice")
    assert store.check_non_gen_key_access(key)[2] != "user_blacklisted"
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO discord_pre_blacklist(entry_uid,username_norm,discord_id)
            VALUES('blocked','old_name',?)""", (DID,))
        assert store.is_pre_blacklisted_locked(conn, DID, "alice")
    with pytest.raises(PreBlacklistError):
        store.rotate_discord_key(DID)
    assert store.check_non_gen_key_access(key)[:4] == (False, 403, "user_blacklisted", MESSAGE)
    assert {r["discord_id"]: r["hit_count"] for r in store.list_pre_blacklist()} == {DID: 1, OTHER: 0}
    assert not store.get_discord_key(DID)
