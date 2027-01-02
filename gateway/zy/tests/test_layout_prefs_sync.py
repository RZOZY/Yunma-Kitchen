"""V2.8.2 layouts, peer ordering, and the destructive member lifecycle."""
import asyncio
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from gateway.zy import discord_auth, routes, vps_monitor
from gateway.zy._db.layout_prefs import VALID_LAYOUT_PAGES
from gateway.zy.db import ZyStore
from gateway.zy.identity import member_token
from gateway.zy.peer_sync import PeerConfig

DID = "123456789012345678"
OTHER = "234567890123456789"
KEY = "user:" + DID
ADMIN = "admin:global"
PORTAL_URL = "/api/portal/layout-prefs"
ADMIN_URL = "/__zy/admin/layout-prefs"
BATCH = "/__zy/admin/discord-users/batch"
BASE = {"base_subject_gen": 1, "base_reset_epoch": 0}
CAP = "v2.8.2_layout_purge"
SUBJECTS = "ui_layout_subjects"
PREFS = "ui_layout_prefs"


@pytest.fixture
def node(monkeypatch):
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "layout-tests-only")
    monkeypatch.setattr(vps_monitor, "get_vps_metrics", lambda: {})

    def make(name):
        return ZyStore(tmp_path / (name + ".db"), data_dir=tmp_path,
                       peer_config=PeerConfig(name, "primary", "", ""))

    with TemporaryDirectory() as directory:
        tmp_path = Path(directory)
        monkeypatch.setenv("EGG_DATA_DIR", directory)
        yield make


@pytest.fixture
def store(node):
    return node("a")


def login(store, did=DID):
    return store.issue_or_get_discord_key(discord_id=did, username="member")[0]


def item(mode=1, panel="a1", page="profile"):
    return dict(page_id=page, panel_id=panel, pin_mode=mode)


def write(store, *items, sv=1, now=None, **fields):
    return store.write_layout_prefs(KEY, "portal", {**BASE, "items": list(items), **fields},
                                    session_ver=sv, now=now)


def rows(store, table):
    with closing(store._connect()) as conn:
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]


@pytest.fixture
def client(store, monkeypatch):
    monkeypatch.setattr(routes, "get_store", lambda: store)
    monkeypatch.setattr(store, "has_complete_upstream_caps", lambda: True)

    def authorize(request):
        if request.headers.get("x-admin") != "yes":
            return JSONResponse({}, 401)

    def stepup(request):
        if request.headers.get("x-step") != "yes":
            return JSONResponse({"code": "stepup_required"}, 428)

    app = FastAPI()
    app.include_router(routes.build_zy_router(
        get_http_client=lambda: None, require_admin_api=authorize, require_stepup=stepup,
        admin_cookie_ok=lambda _: True, get_admin_csrf=lambda _: "", get_upstream_url=lambda: "",
        get_upstream_admin_token=lambda: "", is_https_request=lambda _: False))
    with TestClient(app, headers={"x-admin": "yes"}) as http:
        yield http


def sign_in(client, store, did=DID):
    user = login(store, did)
    client.cookies.set(discord_auth.PORTAL_COOKIE_NAME,
                       discord_auth.issue_portal_session(did, session_ver=user["session_ver"]))


def snapshot(response, *, conflict=False, reset=False):
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    data = response.json()
    snap = data["layout_prefs"]
    assert set(snap) == {"surface", "prefs_subject", "subject_gen", "reset_epoch", "items"}
    for panel in snap["items"]:
        assert set(panel) == {"page_id", "panel_id", "pin_mode", "revision", "updated_at"}
    extra = {"message": "已恢复默认面板布局"} if reset else {}
    assert data == {"ok": True, "conflict": conflict, **extra, **snap, "layout_prefs": snap}
    for private in (DID, OTHER, "subject_key", "discord_id", "origin_node", "purged"):
        assert private not in response.text
    return snap


def test_schema_and_registry(store):
    assert VALID_LAYOUT_PAGES == {
        "portal": {"lottery", "arena", "ticket", "models", "records", "profile", "guide"},
        "admin": {"accounts", "keys", "quotas", "settings", "logs", "audit", "mihomo", "monitor", "admin-security"},
    }
    with closing(store._connect()) as conn:
        for table in (SUBJECTS, PREFS):
            conn.execute(f"SELECT rowid FROM {table}")
            assert [r[2] for r in conn.execute(f"PRAGMA index_info(idx_{table}_updated)")] == ["updated_at"]
        assert "purged" not in {r[1] for r in conn.execute(f"PRAGMA table_info({PREFS})")}
        for key, surface, gen, purged, epoch in [
            (ADMIN, "portal", 1, 0, 0), (KEY, "admin", 1, 0, 0), (ADMIN, "admin", 1, 1, 0),
            (KEY, "portal", 0, 0, 0), (KEY, "portal", 1, 2, 0), (KEY, "portal", 1, 0, -1),
        ]:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO ui_layout_subjects VALUES(?,?,?,?,?,'',0)",
                             (key, surface, gen, purged, epoch))
        for value, rev in [(2, 1), (0, 0)]:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO ui_layout_prefs VALUES(?,'portal','profile','aa',1,0,?,?,'',0)",
                             (KEY, value, rev))
    assert not {SUBJECTS, PREFS}.intersection(store.peer.admin_snapshot())
    assert CAP in store.peer.snapshot()["telemetry"]["capabilities"]


@pytest.mark.parametrize("url", [PORTAL_URL, ADMIN_URL])
def test_wire_barriers_seed_and_reset(client, store, monkeypatch, url):
    portal = url == PORTAL_URL
    assert client.get(url, headers={"x-admin": "no"}).status_code == 401
    sign_in(client, store)
    initial = snapshot(client.get(url))
    assert initial["surface"] == ("portal" if portal else "admin")
    public = initial["prefs_subject"]
    if portal:
        assert re.fullmatch("u_[0-9a-f]{16}", public)
    else:
        assert public == ADMIN
    assert initial["subject_gen"] == 1 and initial["reset_epoch"] == 0 and not initial["items"]
    notifications = []

    def notify():
        asyncio.get_running_loop()
        notifications.append(rows(store, PREFS))

    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    panel = item(page="profile" if portal else "accounts")
    auth = {"expected_subject": public} if portal else {}
    for bases in ({}, {"base_subject_gen": 1}, dict(BASE, base_subject_gen=True),
                  dict(BASE, base_reset_epoch=0.0), dict(BASE, base_subject_gen=2), dict(BASE, base_reset_epoch=1)):
        assert snapshot(client.put(url, json={**auth, **bases, "items": [panel]}), conflict=True) == initial
    assert not notifications
    seed = {**auth, "seed_only": True, "items": [panel]}
    first = snapshot(client.put(url, json=seed))
    assert first["items"][0]["revision"] == 1 and notifications[-1][0]["revision"] == 1
    assert snapshot(client.put(url, json=dict(seed, items=[dict(panel, pin_mode=0)]))) == first
    explicit = {**auth, **BASE, "items": [dict(panel, pin_mode=-1, base_rev=999), dict(panel, panel_id="a2")]}
    changed = snapshot(client.put(url, json=explicit))
    assert [(i["pin_mode"], i["revision"]) for i in changed["items"]] == [(-1, 2), (1, 2)]
    assert snapshot(client.put(url, json=seed)) == changed
    assert snapshot(client.put(url, json=explicit))["items"][0]["revision"] == 3
    cleared = snapshot(client.post(url + "/reset", json=auth), reset=True)
    assert cleared == dict(initial, reset_epoch=1)
    assert not rows(store, PREFS)
    assert snapshot(client.put(url, json=explicit), conflict=True) == cleared
    assert snapshot(client.put(url, json=seed)) == cleared
    fresh = snapshot(client.put(url, json=dict(explicit, base_reset_epoch=1)))
    assert fresh["items"][0]["revision"] == 2
    assert snapshot(client.post(url + "/reset", json=auth), reset=True)["reset_epoch"] == 2


def test_portal_models_and_guide_layout_sync(client, store):
    sign_in(client, store)
    public = snapshot(client.get(PORTAL_URL))["prefs_subject"]
    panels = [item(page="models", mode=1), item(page="guide", mode=0)]
    body = {**BASE, "expected_subject": public, "items": panels}
    saved = snapshot(client.put(PORTAL_URL, json=body))
    assert {(p["page_id"], p["panel_id"], p["pin_mode"]) for p in saved["items"]} == {
        ("models", "a1", 1), ("guide", "a1", 0),
    }
    assert snapshot(client.get(PORTAL_URL)) == saved


def test_portal_me_cross_tab_and_ban(client, store):
    sign_in(client, store)
    me = client.get("/api/portal/me")
    assert me.headers["cache-control"] == "private, no-store"
    assert DID not in me.text and "discord_id" not in me.text
    assert me.json()["layout_prefs"] == snapshot(client.get(PORTAL_URL))
    public = me.json()["user"]["prefs_subject"]
    body = {**BASE, "expected_subject": "user:" + public, "items": [item()]}
    assert snapshot(client.put(PORTAL_URL, json=body))["items"]
    sign_in(client, store, OTHER)
    for resp in (client.put(PORTAL_URL, json=body), client.post(PORTAL_URL + "/reset", json=body),
                 client.put(PORTAL_URL, json={}), client.post(PORTAL_URL + "/reset", json={"expected_subject": KEY})):
        assert resp.status_code == 409
        assert resp.json() == {"code": "subject_mismatch", "detail": "登录身份已变更，已放弃旧会话布局写入"}
    assert not snapshot(client.get(PORTAL_URL))["items"]
    store.update_discord_user(OTHER, {"is_banned": True})
    assert "layout_prefs" not in client.get("/api/portal/me").json()
    assert client.get(PORTAL_URL).status_code == 403


@pytest.mark.parametrize("mutation", ["UPDATE discord_users SET session_ver=2",
                                      "UPDATE discord_users SET is_banned=1", "DELETE FROM discord_users"])
@pytest.mark.parametrize("reset", [False, True])
def test_auth_race_is_rechecked_under_write_lock(store, client, monkeypatch, mutation, reset):
    sign_in(client, store)
    public = snapshot(client.get(PORTAL_URL))["prefs_subject"]
    original = store.write_layout_prefs

    def race(*args, **kwargs):
        with closing(store._connect()) as conn, conn:
            conn.execute(mutation)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "write_layout_prefs", race)
    body = {**BASE, "expected_subject": public, "items": [item()]}
    res = client.post(PORTAL_URL + "/reset", json=body) if reset else client.put(PORTAL_URL, json=body)
    assert res.status_code == 401
    assert not rows(store, SUBJECTS) and not rows(store, PREFS)


def test_http_validation_and_atomic_capacity(client, store):
    sign_in(client, store)
    body = {**BASE, "expected_subject": snapshot(client.get(PORTAL_URL))["prefs_subject"]}
    for bad in (item(True), item(-2), item(1.0), item(page="keys"), item(page="unknown"), item(page=""),
                item(page=[]), item(panel="a"), item(panel="A2"), item(panel="_a"), item(panel="a" * 49),
                item(panel="abc\n"), {}, None):
        assert client.put(PORTAL_URL, json=dict(body, items=[item(), bad])).status_code == 400
    assert client.put(PORTAL_URL, json=dict(body, seed_only=True, items=[item(-1)])).status_code == 400
    assert client.put(PORTAL_URL, json=dict(body, subject_key=KEY, items=[item()])).status_code == 400
    panels = [item(panel=f"p{i:03}") for i in range(97)]
    assert client.put(PORTAL_URL, json=dict(body, items=panels[:65])).status_code == 400
    assert not rows(store, PREFS)
    for batch in (panels[:64], panels[64:96]):
        snapshot(client.put(PORTAL_URL, json=dict(body, items=batch)))
    fail = dict(body, items=[dict(panels[0], pin_mode=0), panels[-1]])
    assert client.put(PORTAL_URL, json=fail).status_code == 400
    current = snapshot(client.get(PORTAL_URL))
    assert len(current["items"]) == 96 and current["items"][0]["pin_mode"] == 1
    assert snapshot(client.put(PORTAL_URL, json=dict(body, items=[panels[0]])))["items"][0]["revision"] == 3


def pref(**fields):
    return {**item(), "subject_key": KEY, "surface": "portal", "subject_gen": 1, "reset_epoch": 0,
            "origin_node": "a", "revision": 2, "updated_at": 10.0, **fields}


def subject(**fields):
    return {"subject_key": KEY, "surface": "portal", "subject_gen": 1, "reset_epoch": 0,
            "origin_node": "a", "purged": 0, "updated_at": 10.0, **fields}


def test_partition_seed_explicit_and_reset(node):
    a, b = node("a"), node("b")
    for store in (a, b):
        login(store)
    write(a, item(0), seed_only=True, now=4)
    write(b, item(1), seed_only=True, now=5)
    left, right = a.peer.snapshot(), b.peer.snapshot()
    a.peer.merge(right)
    b.peer.merge(left)
    assert rows(a, PREFS) == rows(b, PREFS) == [pref(pin_mode=0, revision=1, updated_at=4)]
    write(a, item(-1), now=8)
    write(b, item(1), now=8)
    left, right = a.peer.snapshot(), b.peer.snapshot()
    a.peer.merge(right)
    b.peer.merge(left)
    assert rows(a, PREFS) == rows(b, PREFS) == [pref(origin_node="b", updated_at=8)]
    a.write_layout_prefs(KEY, "portal", {}, reset=True, session_ver=1, now=9)
    write(b, item(0), item(panel="new"), now=100)
    left, right = a.peer.snapshot(), b.peer.snapshot()
    a.peer.merge(right)
    b.peer.merge(left)
    for store in (a, b):
        assert not rows(store, PREFS)
        assert write(store, item())[1] is True
    write(a, item(0), base_reset_epoch=1, now=11)
    b.peer.merge(a.peer.snapshot(since=10))
    assert rows(b, PREFS) == rows(a, PREFS)


def test_simultaneous_seed_and_independent_admin_replication(node):
    a, b = node("a"), node("b")
    login(a)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda mode: write(a, item(mode), seed_only=True), (0, 1)))
    assert results[0] == results[1] and results[0][0]["items"][0]["revision"] == 1
    admin_snap, _ = a.write_layout_prefs(ADMIN, "admin", {**BASE, "items": [
        item(page=page) for page in sorted(VALID_LAYOUT_PAGES["admin"])]})
    b.peer.merge(a.peer.snapshot())
    assert len(admin_snap["items"]) == 9 and b.get_layout_prefs(ADMIN, "admin") == admin_snap
    b.write_layout_prefs(ADMIN, "admin", {}, reset=True)
    a.peer.merge(b.peer.snapshot())
    assert a.get_layout_prefs(ADMIN, "admin")["reset_epoch"] == 1
    assert a.get_layout_prefs(KEY, "portal") == results[0][0]


def test_total_order_and_out_of_order_promotion(node):
    panels = [
        pref(panel_id="seed", revision=1, updated_at=20),
        pref(panel_id="seed", revision=1, updated_at=15, pin_mode=0),
        pref(panel_id="seed", revision=1, updated_at=15, origin_node="b"),
        pref(panel_id="seed", revision=1, updated_at=15, origin_node="b", pin_mode=0),
        pref(panel_id="manual", revision=1, updated_at=100), pref(panel_id="manual", pin_mode=-1),
        pref(panel_id="rev", revision=5, updated_at=1), pref(panel_id="rev", revision=4, updated_at=99),
        pref(panel_id="pin", pin_mode=0), pref(panel_id="pin", pin_mode=1),
        pref(panel_id="time", updated_at=9, origin_node="b"), pref(panel_id="time"),
    ]
    subjects = [subject(), subject(updated_at=9), subject(origin_node="b")]
    for name, reverse in (("a", False), ("b", True)):
        store = node(name)
        store.peer.merge({PREFS: panels[::-1] if reverse else panels,
                          SUBJECTS: subjects[::-1] if reverse else subjects})
        assert rows(store, SUBJECTS) == [subjects[-1]]
        assert sorted(rows(store, PREFS), key=lambda i: i["panel_id"]) == [
            panels[i] for i in (5, 9, 6, 2, 11)]
        newer = pref(panel_id="manual", reset_epoch=2, updated_at=1)
        store.peer.merge({PREFS: [newer]})
        assert rows(store, SUBJECTS)[0]["reset_epoch"] == 2 and rows(store, PREFS) == [newer]
        store.peer.merge({SUBJECTS: [subject(purged=1), subject(reset_epoch=5, updated_at=500)],
                          PREFS: [pref(reset_epoch=9)]})
        assert not rows(store, PREFS) and rows(store, SUBJECTS)[0]["purged"] == 1
        store.peer.merge({PREFS: [pref(subject_gen=2)]})
        assert rows(store, PREFS) == [pref(subject_gen=2)]
        assert rows(store, SUBJECTS) == [subject(subject_gen=2)]


def test_peer_trims_after_merge_by_full_sort_key(node):
    panels = [pref(page_id=page, panel_id=f"p{i:02}", revision=2+i%3, updated_at=i%5)
              for page in ("profile", "arena") for i in range(96)]
    expected = sorted(panels, key=lambda p: (p["updated_at"], p["revision"], p["page_id"], p["panel_id"]))[-128:]
    for name, first, last in (("a", panels[:96], panels[96:]), ("b", panels[96:], panels[:96])):
        store = node(name)
        store.peer.merge({PREFS: first})
        store.peer.merge({PREFS: last})
        store.peer.merge({PREFS: first[::-1]})
        def by_panel(p):
            return p["page_id"], p["panel_id"]
        assert sorted(rows(store, PREFS), key=by_panel) == sorted(expected, key=by_panel)


def test_malformed_layout_isolated_from_other_tables(node):
    a, b = node("a"), node("b")
    login(a)
    data = a.peer.snapshot()
    for table, factory in ((SUBJECTS, subject), (PREFS, pref)):
        bad = [None, 1, {}, [], *[{k: v for k, v in factory().items() if k != missing} for missing in factory()]]
        for field, values in {
            "updated_at": [float("nan"), float("inf"), "1", 10**400, True],
            "subject_gen": [0, -1, True, 1.0, 2**53], "reset_epoch": [False, -1, 2**53],
            "origin_node": [[], None], "surface": [[], "other", "admin"],
            "subject_key": ["user:1", "user:1bad", ADMIN, None],
        }.items():
            bad.extend(factory(**{field: value}) for value in values)
        data[table] = bad
    data[SUBJECTS].extend([subject(purged=True), subject(purged=2),
                           subject(surface="admin", subject_key=ADMIN, purged=1)])
    data[PREFS].extend([pref(revision=0), pref(revision=True), pref(revision=2**53),
                        pref(pin_mode=-2), pref(pin_mode=True), pref(panel_id="!"), pref(page_id="keys")])
    b.peer.merge(data)
    assert b.get_discord_user(DID) and b.get_discord_key(DID)
    assert not rows(b, PREFS) and not rows(b, SUBJECTS)
    b.peer.merge({SUBJECTS: [subject()], PREFS: [pref()]})
    with closing(b._connect()) as conn:
        a.peer.merge({table: conn.execute(f"SELECT * FROM {table}").fetchall() for table in (PREFS, SUBJECTS)})
    assert rows(a, PREFS) == [pref()]


def member_data(store):
    login(store)
    write(store, item())
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grants(pt_date,window_idx,discord_id,bucket_id,granted_quota,used_valid)
                     VALUES('2026-01-02',1,?,'test',9,2)""", (DID,))
        # Peers materialize used_valid from per-node counters.
        conn.execute("""INSERT INTO peer_usage_shards VALUES(?,'quota_grant',?,2,0,1)""",
                     (store.peer.config.node_id, f"2026-01-02|1|{DID}|test"))
        conn.execute("""INSERT INTO lottery_applications(pt_date,window_idx,discord_id,bucket_id,requested_quota)
                     VALUES('2026-01-02',2,?,'test',9)""", (DID,))
        conn.execute("""INSERT INTO penalty_events(uid,discord_id,pt_date,reason_code,delta_stacks,stacks_after)
                     VALUES('e1',?,'2026-01-02','test',1,1)""", (DID,))
        conn.executemany("""INSERT INTO penalty_appeals(uid,discord_id,user_reason,status,resolved_at)
                         VALUES(?,?,'test',?,?)""", [("a1", DID, "pending", 0), ("a2", DID, "rejected", 1)])


def assert_purged(store):
    for table in ("discord_users", "api_keys", "user_standing_ledger", "penalty_events", "penalty_appeals", PREFS):
        assert not rows(store, table), table
    assert rows(store, "lottery_applications")[0]["status"] == "cancelled"
    grant = rows(store, "quota_grants")[0]
    assert grant["status"] == "released" and grant["returned_quota"] == 7
    state, = rows(store, SUBJECTS)
    assert (state["subject_gen"], state["purged"], state["reset_epoch"]) == (2, 1, 0)


def test_purge_mfa_stepup_peer_and_target_gates(client, store, monkeypatch):
    member_data(store)
    ref = store.keys_overview()["items"][0]["purge_ref"]
    assert ref == member_token(DID) and re.fullmatch(r"m_[0-9a-f]{12}", ref)
    payload = {"action": "purge_member", "targets": [ref]}
    assert client.post("/__zy/admin/security/penalties/batch", json=payload).status_code == 400
    res = client.post(BATCH, json=payload)
    assert res.status_code == 403 and res.json() == {
        "code": "mfa_setup_required", "detail": "彻底删除成员档案需先在「个人 ▸ 2FA 与设备安全」中启用 TOTP 或 Passkey 二次验证"}
    store.set_settings({"admin_totp_secret_enc": "configured"})
    res = client.post(BATCH, json=payload)
    assert res.status_code == 428 and res.json()["code"] == "stepup_required"
    client.headers["x-step"] = "yes"
    for target in ("@member", "member", ref.upper(), ref + " ", "123", 123, "1"*23):
        res = client.post(BATCH, json=dict(payload, targets=[ref, target]))
        assert res.status_code == 400 and res.json()["detail"] == "彻底删除操作仅接受稳定成员标识"
    store.set_settings({"admin_discord_id": DID})
    assert client.post(BATCH, json=payload).status_code == 400
    with pytest.raises(ValueError, match="不能彻底删除当前站点管理员账号"):
        store.purge_member(DID)
    store.set_settings({"admin_discord_id": ""})
    notifications = []
    monkeypatch.setattr(store.peer, "schedule_notify", lambda: notifications.append(asyncio.get_running_loop()))
    monkeypatch.setattr(store.peer, "enabled", True)
    fetch = AsyncMock(side_effect=[{}, TimeoutError(), {"captured_at": 1, "capabilities": [CAP]},
                                   {"capabilities": [CAP]}])
    monkeypatch.setattr(store.peer, "fetch_remote_telemetry", fetch)
    for cache in ({"captured_at": time.time(), "capabilities": []}, {},
                  {"captured_at": 1, "capabilities": [CAP]}, {}):
        store.peer.remote_telemetry = cache
        res = client.post(BATCH, json=payload)
        assert res.status_code == 409 and res.json() == {
            "code": "peer_upgrade_pending", "detail": "集群对端节点尚未完成 V2.8.2 升级同步，请待双机版本对齐后再执行彻底删档"}
    assert store.get_discord_user(DID) and not notifications
    res = client.post(BATCH, json=dict(payload, targets=[ref, DID]))
    assert res.status_code == 200 and res.json()["succeeded"] == 1 and DID not in res.text
    assert fetch.await_count == 4 and len(notifications) == 1
    assert_purged(store)


def test_purge_replication_blocks_all_seven_tables_and_allows_relogin(node):
    a, b, c = node("a"), node("b"), node("c")
    member_data(a)
    before = a.peer.snapshot()
    b.peer.merge(before)
    kid = before["api_keys"][0]["key_id"]
    ts = time.time() + 60
    assert a.purge_member(DID, now=ts)
    assert_purged(a)
    gone = {(r["entity_type"], r["entity_key"]) for r in rows(a, "peer_tombstones")}
    assert {("api_key", kid), ("discord_user", DID), ("member_purge", DID)} <= gone
    purge = a.peer.snapshot()
    # Isolate the member tombstone from both the compatibility tombstones and status updates.
    barrier = {SUBJECTS: purge[SUBJECTS], "peer_tombstones": [
        t for t in purge["peer_tombstones"] if t["entity_type"] == "member_purge"]}
    b.peer.merge(barrier)
    assert_purged(b)
    c.peer.merge(barrier)
    for store in (a, b, c):
        store.peer.merge(before)
    assert_purged(a)
    assert_purged(b)
    for table in ("discord_users", "api_keys", "user_standing_ledger", "penalty_events",
                  "penalty_appeals", "quota_grants", "lottery_applications", PREFS):
        assert not rows(c, table)
    with pytest.raises(ValueError):
        a.issue_or_get_discord_key(discord_id=DID, username="member", activate_lease=False)
    assert rows(a, SUBJECTS)[0]["purged"] == 1
    fresh = login(a)
    sv = fresh["session_ver"]
    assert 1 < sv < 2**52 and rows(a, "discord_users")[0]["created_at"] > ts
    assert rows(a, "api_keys")[0]["created_at"] > ts
    assert rows(a, SUBJECTS)[0]["subject_gen"] == 3
    assert not write(a, item(), seed_only=True, sv=sv)[0]["items"]
    assert write(a, item(), sv=sv)[1]
    snap, conflict = write(a, item(0), sv=sv, base_subject_gen=3)
    assert not conflict and snap["items"][0]["revision"] == 2
    assert login(a)["session_ver"] == sv
    b.peer.merge(a.peer.snapshot())
    b.peer.merge(purge)
    b.peer.merge(before)
    for store in (a, b):
        assert store.get_layout_prefs(KEY, "portal") == snap
        assert store.get_discord_user(DID)["session_ver"] == sv
        assert store.get_discord_key(DID)["key_id"] != kid
    # Appeal resolution is a separate clock and can be newer than the purge.
    appeal = dict(before["penalty_appeals"][0], resolved_at=ts+1, status="approved")
    b.peer.merge({"penalty_appeals": [appeal]})
    b.peer.merge(barrier)
    assert rows(b, "penalty_appeals")[0]["resolved_at"] == ts+1
    c.peer.merge({
        "quota_grants": [dict(before["quota_grants"][0], created_at=ts+1, updated_at=ts+1)],
        "lottery_applications": [dict(before["lottery_applications"][0], updated_at=ts+1)],
        "penalty_events": [dict(before["penalty_events"][0], created_at=ts+1)],
    })
    c.peer.merge(barrier)
    assert rows(c, "quota_grants")[0]["status"] == "active"
    assert rows(c, "lottery_applications")[0]["status"] == "pending"
    assert rows(c, "penalty_events")[0]["created_at"] == ts+1


def test_tombstone_only_reopen_once(store):
    store.peer.merge({"peer_tombstones": [{"entity_type": "member_purge", "entity_key": DID,
                                          "deleted_at": time.time(), "origin_node": "b"}]})
    sv = login(store)["session_ver"]
    assert sv != 1
    snap, conflict = write(store, item(), sv=sv, base_subject_gen=2)
    assert not conflict
    login(store)
    assert store.get_layout_prefs(KEY, "portal") == snap


def test_archived_purge_preserves_pre_blacklist(store, client):
    member_data(store)
    assert not store.kick_delete(DID, reason="lease_expired", now=time.time()+8*86400)
    assert store.kick_delete(DID, reason="guild_revoked", now=time.time()+8*86400)
    archived, = store.keys_overview()["items"]
    assert archived["is_expired_archived"] and archived["purge_ref"] == member_token(DID)
    store.add_pre_blacklist_entries([DID])
    blacklist = rows(store, "discord_pre_blacklist")
    assert blacklist and rows(store, PREFS)
    store.set_settings({"admin_totp_secret_enc": "configured"})
    response = client.post(BATCH, headers={"x-step": "yes"},
                           json={"action": "purge_member", "targets": [archived["purge_ref"]]})
    assert response.json()["succeeded"] == 1
    assert_purged(store)
    assert rows(store, "discord_pre_blacklist") == blacklist
    with pytest.raises(ValueError):
        login(store)


def test_ordinary_removal_and_permanent_ban_preserve_layout(store):
    login(store)
    snap, _ = write(store, item())
    assert not store.kick_delete(DID, reason="lease_expired", now=time.time()+8*86400)
    for reason in ("", "guild_revoked"):
        assert store.kick_delete(DID, reason=reason, now=time.time()+8*86400)
        login(store)
        assert store.get_layout_prefs(KEY, "portal") == snap
    for count in range(1, 4):
        store.update_discord_user(DID, {"is_banned": True})
        if count == 1:
            appeal = store.submit_penalty_appeal(DID, "please review")
            store.resolve_penalty_appeal(appeal["appeal_id"], decision="reject")
        else:
            with closing(store._connect()) as conn, conn:
                store._sweep_members_locked(conn, time.time()+8*86400)
        assert store.get_standing(DID)["ban_count"] == count
        assert store.get_layout_prefs(KEY, "portal") == snap
        if count < 3:
            login(store)
    with pytest.raises(ValueError, match="永久"):
        login(store)
    assert store.get_layout_prefs(KEY, "portal") == snap
