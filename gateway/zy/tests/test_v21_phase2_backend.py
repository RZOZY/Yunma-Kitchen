"""Offline contracts for tier caching, portal access, retired APIs and member self-service."""
import asyncio
import base64
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw
from gateway.zy import admin_auth, db, discord_auth, peer_sync, time_utils, token_crypto
from gateway.zy._db import admin_settings
from gateway.zy._db.users_keys import is_destroyed_key_value
from gateway.zy._routes import context

ADMIN = "/__zy/admin/"
HOST = "admin.kitchen.test"
PUBLIC = "https://kitchen.test"
SECRET = "test-only-kitchen-portal-secret"
DID = "10002"
ADMIN_ID = "999001"
BUCKET = "pg-gemini-4-carbon"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "fixture-password")
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "test-only-kitchen-admin-secret")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", SECRET)
    monkeypatch.setenv("PUBLIC_BASE_URL", PUBLIC)
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setattr(gw, "_LOGIN_FAILS", {})
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", HOST)
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", True)
    monkeypatch.setattr(gw, "_client", None)
    monkeypatch.setattr(discord_auth, "LOGIN_IP_LIMITER", db.SlidingWindowRateLimiter(window_seconds=60))
    local = db.ZyStore(tmp_path / "gateway/egg.db", data_dir=tmp_path,
                       peer_config=peer_sync.PeerConfig("solo", "primary", "", ""))
    monkeypatch.setattr(db, "_GLOBAL_STORE", local)
    return local


def login_admin(origin):
    client = TestClient(gw.app, base_url=origin, follow_redirects=False)
    assert client.post("/__gateway/login", json={"password": "fixture-password"}).status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["gw_csrf"]
    return client


@pytest.fixture
def admin(store):
    return login_admin("https://" + HOST)


@pytest.fixture
def portal(store):
    return TestClient(gw.app, base_url=PUBLIC, follow_redirects=False)


def sign_in(store, portal):
    user, key = store.issue_or_get_discord_key(discord_id=DID, username="alice", global_name="小云", avatar="a" * 32)
    session = discord_auth.issue_portal_session(DID, session_ver=user["session_ver"])
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, session)
    return key


def test_tier_reference_nonblocking_swr_and_forced_fallback(admin, monkeypatch):
    # Advance just the cache clock. Queue both upstream requests behind a barrier.
    stamp = 100.0
    monkeypatch.setattr(context, "time", SimpleNamespace(monotonic=lambda: stamp))
    calls = []
    tier = "Pro"
    release = asyncio.Event()
    started = asyncio.Event()
    finished = asyncio.Event()
    refresh = context.RouteContext._refresh_tiers

    async def watch_refresh(*args):
        await refresh(*args)
        finished.set()

    monkeypatch.setattr(context.RouteContext, "_refresh_tiers", watch_refresh)

    async def upstream(request):
        calls.append(request.url.path)
        if len(calls) % 2 == 0:
            started.set()
        await release.wait()
        if tier is None:
            if request.url.path == "/v1beta/models":
                raise httpx.ReadTimeout("offline", request=request)
            return httpx.Response(503)
        if tier == "Pro":
            await asyncio.sleep(1.0)
        if request.url.path == "/rotation/matrix":
            return httpx.Response(200, json={"accounts": [{"tier": tier}, {"tier": "Free", "enabled": False}],
                                             "tier_quotas": {tier: 42}})
        models = [{"name": "models/gemini-4-neon"}]
        if tier == "Free":
            models.append({"name": "models/gemini-4-carbon"})
        return httpx.Response(200, json={"models": models})

    async def run():
        nonlocal stamp, tier
        path = ADMIN + "tier-reference"
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as pool,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=gw.app), base_url="https://" + HOST,
                              cookies=admin.cookies) as client,
        ):
            monkeypatch.setattr(gw, "_client", pool)

            async def quick_read():
                start = time.perf_counter()
                result = await client.get(path)
                elapsed = time.perf_counter() - start
                assert result.status_code == 200
                assert elapsed < 0.050, f"tier-reference took {elapsed * 1000:.1f} ms"
                return result.json()

            cold = await quick_read()
            assert cold["buckets"] and cold["reference_rows"] and cold["tier_quotas"] == {}
            await asyncio.wait_for(started.wait(), 1)
            assert (await quick_read()) == cold
            release.set()
            # Wait for the TTL to be recorded, not just for the matrix to arrive.
            await asyncio.wait_for(finished.wait(), 2)
            fresh = await quick_read()
            assert fresh["account_tier_counts"] == {"Free": 0, "Pro": 1, "Ultra": 0}
            assert fresh["live_model_count"] == 1
            assert sorted(calls) == ["/rotation/matrix", "/v1beta/models"]

            tier = "Ultra"
            release.clear()
            started.clear()
            finished.clear()
            stamp += 44
            assert (await quick_read())["tier_quotas"] == {"Pro": 42}
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(started.wait(), 0.02)
            stamp += 2
            assert (await quick_read())["tier_quotas"] == {"Pro": 42}
            await asyncio.wait_for(started.wait(), 1)
            assert (await quick_read())["tier_quotas"] == {"Pro": 42}
            release.set()
            await asyncio.wait_for(finished.wait(), 1)
            refreshed = await quick_read()
            assert refreshed["tier_quotas"] == {"Ultra": 42}
            assert len(calls) == 4
            tier = "Free"
            forced = await client.get(path + "?refresh=1")
            assert forced.status_code == 200
            assert forced.json()["account_tier_counts"] == {"Free": 1, "Pro": 0, "Ultra": 0}
            assert forced.json()["live_model_count"] == 2
            assert len(calls) == 6
            tier = None
            fallback = await client.get(path + "?refresh=1")
            assert fallback.status_code == 200 and fallback.json() == forced.json()
            assert len(calls) == 8

    asyncio.run(run())


def share_browser(admin, portal):
    # Only the parent-domain browser identifier may cross hosts.
    portal.cookies.set("zy_browser_id", admin.cookies["zy_browser_id"], domain=".kitchen.test")


def assert_navigation_only(store, portal, target, location="/portal"):
    before = store.peer.admin_snapshot()
    cookies = dict(portal.cookies)
    response = portal.get(target)
    assert response.status_code == 302 and response.headers["location"] == location
    assert response.headers["referrer-policy"] == "no-referrer"
    assert not response.headers.get_list("set-cookie")
    assert dict(portal.cookies) == cookies
    assert not {"zy_portal_admin_lease", "gw_admin", "gw_csrf", "gw_stepup"} & set(portal.cookies)
    assert store.peer.admin_snapshot() == before  # No nonce consumption or lease mutation.


def test_clean_slate_bridge_is_read_only_even_on_replay_and_prefetch(store, admin, portal):
    path = ADMIN + "portal-bridge"
    assert admin.get(path).status_code == 400
    store.set_settings({"admin_discord_id": ADMIN_ID, "site_maintenance_closed": "1", "public_base_url": PUBLIC})
    local = login_admin("http://127.0.0.1:3001").get(path)
    assert local.status_code == 302 and local.headers["location"].startswith("/auth/portal-bridge?ticket=")
    for site in ("same-site", "cross-site"):
        assert admin.get(path, headers={"Sec-Fetch-Site": site}).status_code == 403
    assert admin.post(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert admin.get(path, headers={"Referer": PUBLIC + "/"}).status_code == 403
    before = time.time()
    redirect = admin.get(path, headers={"Sec-Fetch-Site": "same-origin"})
    assert redirect.status_code == 302 and redirect.headers["cache-control"] == "no-store"
    target = redirect.headers["location"]
    assert target.startswith(PUBLIC + "/auth/portal-bridge?ticket=")
    ticket = parse_qs(urlsplit(target).query)["ticket"][0]
    payload, signature = ticket.split(".")
    assert signature == hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    proof = discord_auth.verify_portal_bridge_ticket(ticket, "admin_to_portal")
    assert not discord_auth.verify_portal_bridge_ticket(ticket, "portal_to_admin")
    assert proof["direction"] == "admin_to_portal" and proof["target_page"] == "lottery"
    assert proof["did"] == ADMIN_ID and proof["nonce"] and before + 30 <= proof["exp"] <= time.time() + 30
    session = admin_auth.read_token(gw._admin_secret(), admin.cookies["gw_admin"], "session")
    lease = store.get_admin_unlock_lease(session["lease_id"])
    for field in ("lease_id", "admin_ver", "write_epoch", "browser_bind_hash"):
        assert proof[field] == lease[field]
    assert proof["browser_bind_hash"] == admin_auth.token_hash(admin.cookies["zy_browser_id"])
    assert discord_auth.parse_portal_session_full(ticket) == (None, None)
    assert not discord_auth.consume_oauth_state(ticket, store=store)[0]
    assert_navigation_only(store, portal, target)
    share_browser(admin, portal)
    assert_navigation_only(store, portal, target + "x")
    for header in ("Purpose", "Sec-Purpose"):
        response = portal.get(target, headers={header: "prefetch"})
        assert response.status_code == 204 and "set-cookie" not in response.headers
    for _ in range(2):
        assert_navigation_only(store, portal, target)
    assert store.keys_overview()["counts"]["all"] == 0
    assert store.get_discord_user(ADMIN_ID) is None and store.get_discord_key(ADMIN_ID) is None
    assert portal.get("/api/portal/me").status_code == 401
    portal.cookies.clear()
    sign_in(store, portal)
    denied = portal.get("/api/portal/me")
    assert denied.status_code == 503 and denied.json()["error"] == "site_maintenance"


def test_bridge_expiry_and_changed_admin(store, admin, portal, monkeypatch):
    store.set_settings({"admin_discord_id": ADMIN_ID, "site_maintenance_closed": "1", "public_base_url": PUBLIC})
    user, _ = store.issue_or_get_discord_key(discord_id=ADMIN_ID, username="admin")
    session = discord_auth.issue_portal_session(ADMIN_ID, session_ver=user["session_ver"])
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, session, domain="kitchen.test")
    assert admin.post(ADMIN + "portal-bridge", json={"target_page": "../admin"}).status_code == 400
    response = admin.post(ADMIN + "portal-bridge")
    assert response.status_code == 200
    issued = response.json()
    assert issued["ok"] and issued["expires_in"] == 30
    target = issued["bridge_url"]
    assert target.startswith(PUBLIC + "/auth/portal-bridge?ticket=")
    assert_navigation_only(store, portal, target)  # Same identity, wrong browser.
    share_browser(admin, portal)
    assert_navigation_only(store, portal, target, "/portal#lottery")
    store.set_settings({"admin_discord_id": "99"})
    assert_navigation_only(store, portal, target)
    store.set_settings({"admin_discord_id": ADMIN_ID})
    future = time.time() + 31
    monkeypatch.setattr(discord_auth, "time", SimpleNamespace(time=lambda: future))
    assert_navigation_only(store, portal, target)


@pytest.mark.parametrize("page", ["lottery", "arena", "ticket", "records", "profile"])
def test_bridge_same_account_preserves_session_key_and_activation(store, admin, portal, page):
    store.set_settings({"admin_discord_id": ADMIN_ID, "public_base_url": PUBLIC})
    share_browser(admin, portal)
    user, key = store.issue_or_get_discord_key(discord_id=ADMIN_ID, username="admin")
    session = discord_auth.issue_portal_session(ADMIN_ID, session_ver=user["session_ver"])
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, session, domain="kitchen.test")
    issued = admin.post(ADMIN + "portal-bridge", json={"target_page": page}).json()
    ticket = parse_qs(urlsplit(issued["bridge_url"]).query)["ticket"][0]
    proof = discord_auth.verify_portal_bridge_ticket(ticket, "admin_to_portal")
    assert proof["target_page"] == page
    for _ in range(2):
        assert_navigation_only(store, portal, issued["bridge_url"], "/portal#" + page)
    assert portal.cookies[discord_auth.PORTAL_COOKIE_NAME] == session
    after = store.get_discord_user(ADMIN_ID)
    for field in ("session_ver", "activated_at", "activated_until"):
        assert after[field] == user[field]
    assert store.get_discord_key(ADMIN_ID)["key_value"] == key["key_value"]
    store.update_discord_user(ADMIN_ID, {"is_banned": True})
    assert_navigation_only(store, portal, issued["bridge_url"])


def test_bridge_never_overwrites_another_portal_account(store, admin, portal):
    store.set_settings({"admin_discord_id": ADMIN_ID, "public_base_url": PUBLIC})
    share_browser(admin, portal)
    sign_in(store, portal)
    session = portal.cookies[discord_auth.PORTAL_COOKIE_NAME]
    target = admin.get(ADMIN + "portal-bridge", params={"target_page": "profile"}).headers["location"]
    assert_navigation_only(store, portal, target)
    assert store.get_discord_key(ADMIN_ID) is None
    assert portal.cookies[discord_auth.PORTAL_COOKIE_NAME] == session
    assert store.get_discord_user(ADMIN_ID) is None


def test_public_state4_portal_bridge_uses_direct_navigation(store, portal, monkeypatch):
    secret = "A"*32
    store.set_settings({"admin_discord_id": ADMIN_ID, "public_base_url": PUBLIC,
                        "admin_totp_secret_enc": token_crypto.encrypt_secret(secret, aad=admin_auth.TOTP_AAD)})
    user, _ = store.issue_or_get_discord_key(discord_id=ADMIN_ID, username="admin")
    session = discord_auth.issue_portal_session(ADMIN_ID, session_ver=user["session_ver"])
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, session, domain="kitchen.test")
    portal.headers["Origin"] = PUBLIC
    unlocked = portal.post("/api/portal/admin/unlock/totp", json={"code": admin_auth.totp_code(secret)})
    assert unlocked.status_code == 200 and unlocked.json()["same_origin_admin"]
    portal.headers["X-CSRF-Token"] = portal.cookies["gw_csrf"]
    issue = Mock(side_effect=AssertionError("Same-origin navigation must not mint tickets"))
    monkeypatch.setattr(discord_auth, "issue_portal_bridge_ticket", issue)
    path = ADMIN + "portal-bridge"
    before = dict(portal.cookies)
    for page in ("lottery", "profile"):
        post = portal.post(path, json={"target_page": page})
        assert post.status_code == 200 and post.json() == {"ok": True, "bridge_url": "/portal#" + page}
        get = portal.get(path, params={"target_page": page})
        assert get.status_code == 302 and get.headers["location"] == "/portal#" + page
        assert "set-cookie" not in get.headers and "set-cookie" not in post.headers
    issue.assert_not_called()
    assert dict(portal.cookies) == before


def test_closed_site_oauth_allows_only_admin(store, portal, monkeypatch):
    store.set_settings({"admin_discord_id": ADMIN_ID, "site_maintenance_closed": "1",
                        "discord_client_id": "app", "discord_client_secret": "secret",
                        "discord_allowed_guild_ids": "900100", "discord_required_role_ids": "",
                        "discord_blocked_role_ids": ""})

    def discord(request):
        data = {
            "/api/v10/oauth2/token": {"access_token": "fixture", "refresh_token": "refresh"},
            "/api/v10/users/@me": {"id": identity, "username": "member"},
            "/api/v10/users/@me/guilds/900100/member": {"roles": [], "pending": False},
        }
        return httpx.Response(200, json=data[request.url.path])

    client = httpx.AsyncClient(transport=httpx.MockTransport(discord))
    monkeypatch.setattr(gw, "_client", client)
    try:
        for identity in (DID, ADMIN_ID):
            start = portal.get("/auth/discord/login")
            state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
            callback = portal.get("/auth/discord/callback", params={"state": state, "code": "code"})
            assert callback.status_code == 302
            if identity != ADMIN_ID:
                assert "reason=site_maintenance" in callback.headers["location"]
                assert store.get_discord_user(identity) is None
            else:
                assert callback.headers["location"] == "/portal?login=success"
                assert portal.get("/api/portal/me").json()["user"]["is_admin"]
    finally:
        asyncio.run(client.aclose())


def test_retired_management_routes_and_fixed_lottery(store, admin):
    for method, route in (
        ("GET", "upstreams"), ("POST", "upstreams"), ("PUT", "upstreams/test"),
        ("DELETE", "upstreams/test"), ("POST", "upstreams/test/refresh"),
        ("GET", "ops/logs"), ("POST", "ops/restart"),
    ):
        assert admin.request(method, ADMIN + route).status_code == 404
    assert admin.get("/__zy/peer/ops-logs").status_code == 404
    assert not hasattr(store.peer, "fetch_remote_ops_logs")
    assert admin.get("/unregistered").status_code == 404

    fixed = {"enabled": True, "weight_alpha": 1.2, "pity_multiplier": 1.25, "penalty_factor": 0.5}
    attempted = {"enabled": False, "weight_alpha": 3.0, "pity_multiplier": 2.5, "penalty_factor": 0.1}
    fields = {f"lottery_{k}": v for k, v in attempted.items() if k != "enabled"}
    fields["lottery_mode_enabled"] = False
    original = {k: store.get_setting(k) for k in fields}
    assert admin.post(ADMIN + "settings", json=fields).status_code == 200
    assert fixed.items() <= store.get_lottery_config().items()
    answer = admin.post(ADMIN + "lottery/config", json={
        **fields, **attempted, "window_minutes": 17,
    }).json()["config"]
    assert answer["enabled"] is True and answer["window_minutes"] == 17
    assert fixed.items() <= answer.items() and fixed.items() <= store.get_lottery_config().items()
    assert {k: store.get_setting(k) for k in fields} == original
    # Old installations may already have custom settings on disk.
    store.set_settings(fields)
    assert store.is_lottery_mode_enabled() is True
    assert fixed.items() <= store.get_lottery_config().items()
    weight = db.compute_applicant_weight(requested_quota=20, min_claim=10, loss_streak=2, penalty_stacks=1)
    assert weight == pytest.approx((10 / 20) ** 1.2 * 1.25 ** 2 * 0.5)


def test_new_admin_endpoints_require_login(store):
    guest = TestClient(gw.app, base_url="https://" + HOST)
    for method, route in (
        ("GET", "tier-reference"), ("GET", "portal-bridge"), ("POST", "portal-bridge"),
        ("GET", "logs"), ("DELETE", "logs?all=true"), ("POST", "logs/clear"),
        ("GET", "announcements"), ("PUT", "announcements"),
    ):
        assert guest.request(method, ADMIN + route).status_code == 401


def test_log_filters_avatar_daily_groups_and_clear(store, admin, portal, monkeypatch):
    key = sign_in(store, portal)
    path = ADMIN + "logs"
    now = 1_800_000_000.0
    monkeypatch.setattr(time_utils, "time", SimpleNamespace(time=lambda: now))
    today, yesterday = db.pt_date_key(now), db.pt_date_key(now - 86400)
    details = dict(key_id=key["key_id"], key_name="old-name", discord_id=DID, model="carbon",
                   duration_ms=20, save_payload=True, request_payload="private")
    previous = store.record_log(**details, status_code=200, now=now - 86400)
    good = store.record_log(**details, status_code=200, now=now)
    failed = store.record_log(**details, status_code=503, error_message="pool empty", now=now)
    other = store.record_log(key_id="k", key_name="removed", discord_id="111", model="neon",
                             duration_ms=12, status_code=0, now=now)
    result = admin.get(path, params={"limit": 1}).json()
    assert result["ok"] and result["today_date"] == today
    assert [row["id"] for row in result["items"]] == [other]
    assert result["items"][0]["display_name"] == "removed"
    assert result["daily_groups"] == [
        {"pt_date": today, "total": 3, "ok": 1, "err": 2},
        {"pt_date": yesterday, "total": 1, "ok": 1, "err": 0},
    ]
    result = admin.get(path, params={"member": "小云", "model": "carbon", "status": "err",
                                     "search": "pool empty", "pt_date": today}).json()
    item, = result["items"]
    assert item["id"] == failed and item["username"] == "alice" and item["display_name"] == "小云"
    assert item["avatar"] == "a" * 32 and item["avatar_url"] == f"/__zy/admin/avatar/{'a'*32}"
    assert "request_payload" not in item and "response_payload" not in item
    assert result["daily_groups"] == [{"pt_date": today, "total": 1, "ok": 0, "err": 1}]
    for params, expected in (
        ({"member": "alice"}, [failed, good, previous]), ({"member": DID, "status": "ok"}, [good, previous]),
        ({"status": "err"}, [other, failed]),
        ({"model": "neon"}, [other]), ({"search": "pool"}, [failed]), ({"pt_date": yesterday}, [previous]),
    ):
        rows = store.query_logs(**params)
        assert [r["id"] for r in rows] == expected
        assert admin.get(path, params=params).json()["items"] == rows

    for body in ({}, [], {"pt_date": "2026-02-30"}, {"pt_date": today, "all": True}, {"all": "false"}):
        assert admin.request("DELETE", path, json=body).status_code == 400
    assert admin.post(path + "/clear?all=1", json={"pt_date": today}).status_code == 400
    assert admin.delete(path, params={"pt_date": yesterday}).json() == {"ok": True, "deleted": 1}
    assert [r["id"] for r in store.query_logs()] == [other, failed, good]
    assert admin.post(path + "/clear?all=true").json() == {"ok": True, "deleted": 3}
    assert admin.get(path).json()["daily_groups"] == []
    assert admin.delete(path + "?all=1").json() == {"ok": True, "deleted": 0}


def test_log_retention_exact_seven_day_boundary(store):
    now = time.time()
    cutoff = now - 7 * 86400
    args = dict(key_id="key", key_name="k", model="carbon", duration_ms=10, status_code=200)
    store.record_log(**args, now=cutoff - 1)
    boundary = store.record_log(**args, now=cutoff)
    recent = store.record_log(**args, now=now)
    assert [row["id"] for row in store.query_logs()] == [recent, boundary]
    assert store.prune_old_logs(now=now) == 0
    assert store.prune_old_logs(now=now + 1) == 1
    assert [row["id"] for row in store.query_logs()] == [recent]


DESTROYED = {"destroyed": True, "enabled": False, "key_value": "",
             "key_preview": "已销毁（空窗保护中）", "save_payload": False}


def use_one(store, value):
    sample_capacity(store)
    slot = store.acquire_quota_slot(value, BUCKET, check_rpm=False)
    assert slot.allowed, slot.message
    store.commit_quota_slot(slot.reservation)


def test_destroy_me_regenerate_and_rotate_preserve_quota(store, portal, admin, monkeypatch):
    assert portal.post("/api/portal/destroy-key").status_code == 401
    original = sign_in(store, portal)
    old = original["key_value"]
    assert old.startswith("sk-egg-")
    assert portal.post("/api/portal/destroy-key", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    store.update_key(original["id"], {"save_payload": True})
    grant = store.grant_direct_ticket(DID, BUCKET, 10)
    use_one(store, old)
    notify = Mock()
    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    assert portal.post("/api/portal/destroy-key").json() == {"ok": True, "key": DESTROYED}
    notify.assert_called_once_with()
    with closing(store._connect()) as conn:
        row = conn.execute("SELECT * FROM api_keys WHERE discord_id=?", (DID,)).fetchone()
        usage = dict(conn.execute("SELECT bucket_id, success_count FROM daily_usage"))
        assert usage == {BUCKET: 1, "__total__": 1}
        active = conn.execute("SELECT status, granted_quota, used_valid FROM quota_grants WHERE id=?",
                              (grant["id"],)).fetchone()
        assert tuple(active) == ("active", 10, 1)
    placeholder = row["key_value"]
    assert placeholder.startswith("destroyed:") and len(placeholder.split(":")[1]) == 32
    assert row["key_id"] == db.compute_key_id(placeholder)
    assert row["id"] == original["id"] and row["enabled"] == 0
    assert store.get_key_by_value(old) is None and store.get_key_by_value(placeholder) is None
    with monkeypatch.context() as patch:
        # Reject both credentials before forwarding any request.
        upstream = Mock(spec=httpx.AsyncClient)
        patch.setattr(gw, "_client", upstream)
        for value in (old, placeholder):
            headers = {"Authorization": "Bearer " + value}
            assert portal.get("/v1/models", headers=headers).status_code == 401
            chat = {"model": BUCKET, "messages": [{"role": "user", "content": "Hello"}]}
            assert portal.post("/v1/chat/completions", headers=headers, json=chat).status_code == 401
        upstream.request.assert_not_called()
    for _ in range(2):
        me = portal.get("/api/portal/me").json()
        assert me["key"] == DESTROYED
        assert me["quota"]["daily_total_used"] == 1 and me["quota"]["daily_total_remaining"] == 9
    assert store.get_discord_key(DID)["key_id"] == row["key_id"]
    member, = admin.get(ADMIN + "keys-overview").json()["discord_users"]
    assert member["key_destroyed"] and not member["key_enabled"]
    assert member["key_preview"] == DESTROYED["key_preview"] and "key_value" not in member
    assert member["today_used"] == 1
    assert store.issue_or_get_discord_key(discord_id=DID, username="alice")[1]["destroyed"]

    for route in ("regenerate-key", "rotate-key"):
        result = portal.post("/api/portal/" + route).json()
        value = result["key"]["key_value"]
        assert value.startswith("sk-egg-") and value != old and store.get_key_by_value(old) is None
        assert result == {"ok": True, "key": {"destroyed": False, "enabled": True, "key_value": value,
                                              "key_preview": db.mask_api_key(value), "save_payload": True}}
        me = portal.get("/api/portal/me").json()
        assert me["key"] == result["key"]
        assert me["quota"]["daily_total_remaining"] == 9 and me["quota"]["lifetime_total_used"] == 1
        assert store.get_key_by_value(value)["id"] == original["id"]
        with monkeypatch.context() as patch:
            patch.setattr(gw, "_client", upstream)
            patch.setattr(gw, "_MODELS_CACHE", {})
            upstream.request.return_value = httpx.Response(200, json={"data": [{"id": BUCKET}]})
            models = portal.get("/v1/models", headers={"Authorization": "Bearer " + value})
            assert models.status_code == 200
            assert [m["id"] for m in models.json()["data"]] == [
                BUCKET, "pg-gemini-4-neon", "pg-gemini-helium",
            ]
        old = value
    assert notify.call_count == 3
    use_one(store, value)
    assert portal.get("/api/portal/me").json()["quota"]["daily_total_remaining"] == 8


def test_destroyed_key_stays_disabled_after_unban_and_missing_key_returns_404(store, portal):
    assert all(is_destroyed_key_value(value) for value in (None, "", "  ", "destroyed:abc"))
    key = sign_in(store, portal)
    assert not is_destroyed_key_value(key["key_value"])
    store.destroy_discord_key(DID)
    store.update_discord_user(DID, {"is_banned": True})
    assert portal.post("/api/portal/regenerate-key").status_code == 403
    store.update_discord_user(DID, {"is_banned": False})
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT enabled FROM api_keys").fetchone()[0] == 0
    assert not store.update_key(key["id"], {"enabled": True})["enabled"]
    store.update_discord_user(DID, {"is_banned": True})
    assert not store.rotate_discord_key(DID)["enabled"]
    store.update_discord_user(DID, {"is_banned": False})
    assert store.get_discord_key(DID)["enabled"]
    with closing(store._connect()) as conn, conn:
        conn.execute("DELETE FROM api_keys WHERE discord_id=?", (DID,))
    for route in ("destroy-key", "regenerate-key", "rotate-key"):
        assert portal.post("/api/portal/" + route).status_code == 404


def test_key_destroy_and_regeneration_peer_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))

    def node(name, role):
        cfg = peer_sync.PeerConfig(name, role, "https://peer.kitchen.test", "test-only-peer-secret")
        root = tmp_path / name
        return db.ZyStore(root / "gateway/egg.db", data_dir=root, peer_config=cfg)

    a, b = node("one", "primary"), node("two", "secondary")
    _, key = a.issue_or_get_discord_key(discord_id=DID, username="member")
    a.issue_or_get_discord_key(discord_id="99", username="second")
    a.grant_direct_ticket(DID, BUCKET, 10)
    use_one(a, key["key_value"])
    active = a.peer.snapshot()
    b.peer.merge(active)
    assert b.get_key_by_value(key["key_value"])["total_used"] == 1
    ready = Barrier(2, timeout=5)

    def destroy(did):
        ready.wait()
        return a.destroy_discord_key(did)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(key["destroyed"] for key in pool.map(destroy, (DID, "99")))
    destroyed = a.peer.snapshot()
    placeholders = {row["key_value"] for row in destroyed["api_keys"]}
    assert len(placeholders) == 2 and all(v.startswith("destroyed:") for v in placeholders)
    b.peer.merge(destroyed)
    b.peer.merge(active)
    assert b.get_discord_key(DID)["destroyed"] and b.get_key_by_value(key["key_value"]) is None
    new = b.rotate_discord_key(DID)
    a.peer.merge(b.peer.snapshot())
    a.peer.merge(destroyed)
    b.peer.merge(a.peer.snapshot())
    for store in (a, b):
        assert store.get_discord_key("99")["destroyed"]
        assert store.get_key_by_value(key["key_value"]) is None
        assert store.get_discord_key(DID)["key_value"] == new["key_value"]
        current = store.get_key_by_value(new["key_value"])
        assert current["enabled"] and current["total_used"] == 1
        quota = store.get_quota_snapshot_for_key(current)
        assert quota["daily_total_used"] == 1 and quota["daily_total_remaining"] == 9


WEBP = "data:image/webp;base64,"
HEADER = b"RIFF\x04\x00\x00\x00WEBP"


def webp_uri(data):
    return WEBP + base64.b64encode(data).decode("ascii")


@pytest.mark.parametrize("raw", [
    None, "invalid json", "{}", {}, [{"text": "notice"}] * 13, [42],
    [{"text": "  ", "image_webp": " "}], [{"text": "a" * 501}],
    [{"text": "a", "id": "i" * 65}], [{"text": "a", "enabled": "false"}],
    [{"text": "a", "mood_type": "html"}],
    [{"text": "a", "mood_type": "kaomoji", "mood_value": "a" * 65}],
    [{"text": "a", "mood_type": "svg", "mood_value": "<icon"}],
    [{"text": "a", "mood_type": "svg", "mood_value": "icon>"}],
])
def test_bad_announcements(raw):
    with pytest.raises(ValueError):
        admin_settings.normalize_announcements(raw)


def test_announcement_boundaries_and_canonical_form():
    raw = [{"id": " i ", "text": " x ", "mood_value": "discard", "extra": 1},
           {"id": "k" * 64, "text": "字" * 500, "mood_type": "kaomoji", "mood_value": "a" * 64}]
    normalized = admin_settings.normalize_announcements(json.dumps(raw))
    assert normalized[0] == {"id": "i", "text": "x", "enabled": True, "mood_type": "none",
                             "mood_value": "", "image_webp": ""}
    assert normalized[1] == {**raw[1], "enabled": True, "image_webp": ""}
    items = admin_settings.normalize_announcements([{"text": "notice"}] * 12)
    assert len({item["id"] for item in items}) == 12
    for size in (12, 65536):
        uri = webp_uri(HEADER.ljust(size, b"\x00"))
        image, = admin_settings.normalize_announcements([{"image_webp": " " + uri + " "}])
        assert image["image_webp"] == uri and image["text"] == ""


def test_bad_webp_and_tagline_rejected_atomically(store, admin, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    assert admin.get(ADMIN + "announcements").json() == {"ok": True, "site_tagline": "", "announcements": []}
    assert store.get_setting("site_announcements_json") == "[]"
    for image in (
        "data:image/png;base64," + webp_uri(HEADER)[len(WEBP):], WEBP + "!!!!",
        webp_uri(HEADER) + "%", webp_uri(HEADER[:11]), webp_uri(b"FAIL" + HEADER[4:]),
        webp_uri(HEADER[:8] + b"WAVE"), webp_uri(HEADER.ljust(65537, b"x")),
    ):
        entries = [{"image_webp": image, "text": "also text"}]
        assert admin.put(ADMIN + "announcements", json={
            "site_tagline": "not saved", "announcements": entries,
        }).status_code == 400
        assert admin.post(ADMIN + "settings", json={
            "site_tagline": "not saved", "site_announcements_json": json.dumps(entries),
        }).status_code == 400
    assert admin.put(ADMIN + "announcements", json={}).status_code == 400
    assert admin.post(ADMIN + "settings", content=b"{", headers={"content-type": "application/json"}).status_code == 400
    assert admin.post(ADMIN + "settings", json={"site_announcements_json": "{"}).status_code == 400
    too_long = "字" * 121
    assert admin.put(ADMIN + "announcements", json={"site_tagline": too_long, "announcements": []}).status_code == 400
    assert admin.post(ADMIN + "settings", json={"site_tagline": too_long}).status_code == 400
    assert store.get_setting("site_tagline") == "" and store.get_setting("site_announcements_json") == "[]"
    notify.assert_not_called()


def test_announcements_push_selection_and_legacy_fallback(store, portal, admin, monkeypatch):
    sign_in(store, portal)
    notify = Mock()
    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    path = ADMIN + "announcements"
    entries = [
        {"id": "  ", "text": " first ", "mood_type": "kaomoji", "mood_value": "  (^-^) "},
        {"id": " draft ", "text": "hidden", "enabled": False},
        {"id": "photo", "image_webp": webp_uri(HEADER.ljust(65536, b"x")), "mood_type": "svg", "mood_value": "star"},
    ]
    tagline = "云" * 120
    saved = admin.put(path, json={"site_tagline": " " + tagline + " ", "announcements": entries}).json()
    notify.assert_called_once_with()
    assert saved["ok"] and saved["site_tagline"] == tagline
    assert admin.get(path).json() == saved
    first, draft, photo = saved["announcements"]
    assert first["id"] and first["text"] == "first" and first["mood_value"] == "(^-^)"
    assert draft["id"] == "draft" and not draft["enabled"]
    assert photo["image_webp"] == entries[2]["image_webp"]
    assert json.loads(store.get_setting("site_announcements_json")) == saved["announcements"]
    choose = Mock(side_effect=[photo, first])
    monkeypatch.setattr(admin_settings, "random", SimpleNamespace(choice=choose))
    for endpoint, expected in (("gate", photo), ("status", first)):
        result = portal.get("/api/portal/" + endpoint).json()
        assert result["site_tagline"] == tagline and result["active_announcement"] == expected
        assert result["announcements"] == [first, photo]
        choose.assert_called_with([first, photo])
    assert choose.call_count == 2

    raw = json.dumps([{"text": " hidden ", "enabled": False}])
    assert admin.post(ADMIN + "settings", json={"site_tagline": " hi ", "site_announcement": " old ",
                                                 "site_announcements_json": raw}).json() == {"ok": True}
    assert notify.call_count == 2
    stored = store.get_announcements()
    assert store.get_setting("site_announcements_json") == json.dumps(stored, ensure_ascii=False, separators=(",", ":"))
    assert stored[0]["id"] and stored[0]["text"] == "hidden"
    gate = portal.get("/api/portal/gate").json()
    assert gate["announcements"] == [] and gate["site_tagline"] == "hi"
    assert gate["active_announcement"] == {"id": "legacy", "text": "old", "mood_type": "none", "mood_value": "",
                                            "image_webp": "", "enabled": True}
    store.set_settings({"site_announcement": " "})
    assert store.pick_active_announcement() is None
    assert admin.put(path, json={"announcements": "[]"}).json() == {"ok": True, "site_tagline": "hi", "announcements": []}


@pytest.fixture(params=["announcements", "settings"])
def save_announcements(request, admin):
    def save(items, tagline):
        if request.param == "settings":
            return admin.post(ADMIN + "settings", json={
                "site_tagline": tagline, "site_announcements_json": json.dumps(items),
            })
        return admin.put(ADMIN + "announcements", json={"site_tagline": tagline, "announcements": items})

    return save


def test_announcement_validation_on_both_admin_routes(save_announcements, store, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    for items in (
        [{"text": "notice"}] * 13,
        [{"text": "notice", "mood_type": "html"}],
        [{"text": "notice", "mood_type": "svg", "mood_value": "<star"}],
        [{"text": "notice", "mood_type": "kaomoji", "mood_value": "star>"}],
        [{"text": " ", "image_webp": ""}],
        [{"text": "notice", "image_webp": "data:image/svg+xml;base64,PHN2Zy8+"}],
    ):
        assert save_announcements(items, "unsaved").status_code == 400, items
    assert store.get_setting("site_tagline") == "" and store.get_announcements() == []
    notify.assert_not_called()


def test_portal_announcements_during_maintenance(save_announcements, store, portal, monkeypatch):
    store.set_settings({"admin_discord_id": DID, "site_maintenance_closed": "1",
                        "site_maintenance_message": "Back soon", "site_announcement": "Legacy notice"})
    sign_in(store, portal)
    notify = Mock()
    monkeypatch.setattr(store.peer, "schedule_notify", notify)
    tagline = "云" * 120
    image = webp_uri(HEADER.ljust(65536, b"x"))
    items = [
        {"id": "welcome", "text": "Hello", "mood_type": "kaomoji", "mood_value": "(^_^)"},
        {"id": "draft", "text": "Draft", "enabled": False},
        {"id": "image", "image_webp": image, "mood_type": "svg", "mood_value": "star"},
        {"id": "plain", "text": "News", "mood_type": "none"},
    ]
    response = save_announcements(items, tagline)
    assert response.status_code == 200 and response.json()["ok"]
    notify.assert_called_once_with()
    enabled = [item for item in json.loads(store.get_setting("site_announcements_json")) if item["enabled"]]
    assert [(item["id"], item["mood_type"]) for item in enabled] == [
        ("welcome", "kaomoji"), ("image", "svg"), ("plain", "none"),
    ]
    assert enabled[1]["image_webp"] == image

    def check_portal(expected, active):
        for path in ("/api/portal/gate", "/api/portal/status"):
            result = portal.get(path)
            assert result.status_code == 200
            data = result.json()
            assert data["site_tagline"] == tagline and data["site_announcement"] == ""
            assert data["maintenance_closed"] is True and data["maintenance_message"] == "Back soon"
            assert data["announcements"] == expected and data["active_announcement"] == active

    choose = Mock(side_effect=lambda choices: choices[-1])
    monkeypatch.setattr(admin_settings, "random", SimpleNamespace(choice=choose))
    check_portal(enabled, enabled[-1])
    assert choose.call_count == 2
    choose.assert_called_with(enabled)
    assert save_announcements([], tagline).status_code == 200
    assert notify.call_count == 2
    check_portal([], None)
    assert choose.call_count == 2
