"""Offline tests for announcement writes and manual ticket accounting."""
import json
import math
import time
from contextlib import closing
from unittest.mock import patch

import pytest

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw
from gateway.zy import db, discord_auth, peer_sync
from gateway.zy.tests.test_v21_phase2_backend import ADMIN, BUCKET, DID, HOST, PUBLIC, SECRET, admin


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "fixture-password")
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "test-only-kitchen-admin-secret")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", SECRET)
    monkeypatch.setenv("PUBLIC_BASE_URL", PUBLIC)
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "1")
    monkeypatch.setattr(gw, "_LOGIN_FAILS", {})
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", HOST)
    monkeypatch.setattr(gw, "_client", None)
    monkeypatch.setattr(discord_auth, "LOGIN_IP_LIMITER", db.SlidingWindowRateLimiter(window_seconds=60))
    local = db.ZyStore(tmp_path / "gateway/egg.db", data_dir=tmp_path,
                       peer_config=peer_sync.PeerConfig("solo", "primary", "", ""))
    monkeypatch.setattr(db, "_GLOBAL_STORE", local)
    local.set_settings({"site_maintenance_closed": "1"})
    yield local
    assert local.get_setting("site_maintenance_closed") == "1"


@pytest.fixture
def key(store):
    _, issued = store.issue_or_get_discord_key(discord_id=DID, username="alice", global_name="Alice", avatar="")
    return issued["key_value"]


@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_announcements(store, admin, method):
    path = ADMIN + "announcements"
    store.set_settings({"site_announcement": "old"})
    assert admin.request(method, path, json={}).status_code == 400
    assert store.get_setting("site_announcement") == "old"
    body = {"announcements": [{"text": "hello"}], "site_tagline": " hi "}
    saved = admin.request(method, path, json=body).json()
    assert saved["site_tagline"] == "hi"
    assert json.loads(store.get_setting("site_announcements_json")) == saved["announcements"]
    assert store.get_setting("site_announcement") == ""
    store.set_settings({"site_announcement": "legacy"})
    assert admin.post(ADMIN + "settings", json={"site_announcements_json": []}).json()["ok"]
    assert store.get_setting("site_announcement") == ""
    assert admin.post("/__zy/admin/mock-sandbox").status_code == 404
    assert admin.post("/api/portal/mock-sandbox").status_code == 404
    assert store.get_setting("site_tagline") == "hi"
    assert store.get_setting("site_announcements_json") == "[]"


def issue(admin, **opts):
    return admin.post(ADMIN + "lottery/grant-direct",
                      json=dict(discord_id=DID, bucket_id=BUCKET, quota=20, **opts))


def row(store, gid):
    with closing(store._connect()) as conn:
        return dict(conn.execute("SELECT * FROM quota_grants WHERE id=?", (gid,)).fetchone())


def acquire(store, key, ts):
    assert store.acquire_quota_slot(key, BUCKET, now=ts).error_type == "site_maintenance"
    # Isolate the maintenance gate on this temporary store only. SQLite stays closed.
    with patch.object(store, "is_maintenance_closed", return_value=False):
        return store.acquire_quota_slot(key, BUCKET, now=ts, check_rpm=False)


def spend(store, key, ts):
    slot = acquire(store, key, ts)
    assert slot.allowed, slot.message
    store.commit_quota_slot(slot.reservation)


def test_cycle_and_validation(store, admin, key):
    grant = issue(admin).json()["grant"]
    assert grant["expire_mode"] == "cycle" and grant["is_manual"]
    with closing(store._connect()) as conn:
        assert grant["expires_at"] == store._next_regular_end_locked(conn, row(store, grant["id"])["created_at"])
    for opts in (dict(duration_minutes=10081), dict(expire_mode="custom", duration_minutes=0),
                 dict(expires_at=time.time()-1), dict(expires_at=time.time()+700000)):
        assert issue(admin, **opts).status_code == 400
    deadline = time.time() + 3600
    assert issue(admin, expires_at=deadline).json()["grant"]["expires_at"] == deadline
    old = row(store, grant["id"])
    assert (old["status"] == "returned" and old["returned_eligible"] == 20) or old["grant_gen"] == 2


def test_cross_day(store, request, key, monkeypatch):
    boundary = db.next_pt_midnight_ts(time.time())
    monkeypatch.setattr(time, "time", lambda: boundary - 60)
    # Authenticate after advancing the clock so the admin session cannot expire mid-test.
    admin = request.getfixturevalue("admin")
    grant = issue(admin, expire_mode="custom", duration_minutes=3).json()["grant"]
    assert grant["expires_at"] == boundary + 120
    ts = boundary + 1
    assert db.pt_date_key(ts) != grant["pt_date"]
    store.tick_lottery_and_audits(now=ts)
    sample_capacity(store, ts)
    spend(store, key, ts)
    me = store.get_portal_lottery_state(DID, now=ts)["my_status"]
    for item in (me["active_grant"], me["latest_win_notice"], store.get_admin_lottery_activity(now=ts)["today_grants"][0]):
        assert item["is_manual"] and item["expires_at"] == grant["expires_at"]
    assert me["active_grant"]["remaining"] == 19
    end = grant["expires_at"]
    store.tick_lottery_and_audits(now=end)
    assert not acquire(store, key, end).allowed
    expired = row(store, grant["id"])
    assert expired["status"] == "expired" and expired["audit_status"] == "exempt_manual"
    assert store.get_portal_lottery_state(DID, now=end)["my_status"]["penalty_stacks"] == 0


@pytest.mark.parametrize("release", [True, False])
def test_pool(store, key, release):
    with closing(store._connect()) as conn:
        conn.execute("UPDATE model_buckets SET daily_pool_override=150 WHERE id=?", (BUCKET,))
        conn.commit()
    boundary = db.next_pt_midnight_ts(time.time())
    ts = boundary - 3600

    def check(now, remaining, reserved):
        sample_capacity(store, now, carbon=remaining)
        pool = next(p for p in store.get_portal_lottery_state(now=now)["pools"] if p["id"] == BUCKET)
        assert pool["raw_daily_pool"] == pool["raw_upstream_cap"] == remaining
        assert pool["manual_reserved"] == pool["manual_reserved_quota"] == reserved
        # The sample guarantees one Carbon lane per available Ultra, at 90 s per call.
        assert pool["available_lanes"] == 1
        time_cap = max(1, math.ceil((db.next_pt_midnight_ts(now) - now) / 90))
        assert pool["time_cap"] == time_cap
        total = min(remaining, time_cap)
        assert pool["daily_pool_total"] == total
        assert pool["daily_pool_remaining"] == total - reserved

    check(ts, 150, 0)
    grant = store.grant_direct_ticket(DID, BUCKET, 20, now=ts, duration_minutes=240)
    check(ts, 150, 20)
    for _ in range(5):
        spend(store, key, ts)
    check(ts + 1, 145, 15)
    if release:
        store.release_active_grant(DID, now=ts)
        check(ts + 2, 145, 0)
    check(grant["expires_at"], 145, 0)  # After reset, the upstream budget binds again.
    assert row(store, grant["id"])["audit_status"] == "exempt_manual"


@pytest.mark.parametrize("legacy", [False, True])
def test_peer(store, key, tmp_path, legacy):
    grant = store.grant_direct_ticket(DID, BUCKET, 20, duration_minutes=10)
    snapshot = store.peer.snapshot()
    if legacy:
        snapshot["quota_grants"][0].pop("expires_at")
    root = tmp_path / "other"
    other = db.ZyStore(root / "gateway/egg.db", data_dir=root,
                       peer_config=peer_sync.PeerConfig("other", "secondary", "", ""))
    other.peer.merge(snapshot)
    assert other.peer.snapshot()["quota_grants"][0]["expires_at"] == (0 if legacy else grant["expires_at"])


@pytest.mark.parametrize("minutes", [1, 10080])
def test_direct_duration_limits(store, admin, key, minutes):
    grant = issue(admin, expire_mode="custom", duration_minutes=minutes).json()["grant"]
    saved = row(store, grant["id"])
    assert grant["duration_minutes"] == minutes
    assert saved["expires_at"] == grant["expires_at"] == saved["created_at"] + minutes * 60
    assert saved["audit_status"] == "exempt_manual"


def test_manual_carryover_pool(store, key):
    boundary = db.next_pt_midnight_ts(time.time())
    grant = store.grant_direct_ticket(DID, BUCKET, 20, now=boundary - 30, duration_minutes=120)
    with closing(store._connect()) as conn:
        conn.execute("UPDATE quota_grants SET used_valid=5 WHERE id=?", (grant["id"],))
        conn.commit()
    for ts, reserved in [(boundary - 1, 15), (boundary, 15), (grant["expires_at"], 0)]:
        sample_capacity(store, ts)
        pools = store.get_portal_lottery_state(now=ts)["pools"]
        assert next(p for p in pools if p["id"] == BUCKET)["manual_reserved"] == reserved
