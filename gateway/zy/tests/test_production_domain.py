"""Production-domain settings, local forwarding and public entry policy."""

import asyncio
import base64
import secrets
import time
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import admin_auth as auth, db, discord_auth, local_login_script, token_crypto

PUBLIC = "https://charity.example.org"
CALLBACK = "/auth/discord/callback"
LOCAL = "http://127.0.0.1:3001"
CF = {
    "CF-Visitor": '{"scheme":"https"}',
    "X-Forwarded-Proto": "https",
    "CF-Connecting-IP": "203.0.113.72",
}


@pytest.mark.parametrize("old", ["", "https://old.trycloudflare.com", "https://keep.example.org"])
@pytest.mark.parametrize("mode", ["quick", "", "disabled"])
def test_existing_database_promotion(tmp_path, monkeypatch, old, mode):
    path = tmp_path / "egg_relay.db"
    for name in ("PUBLIC_BASE_URL", "DISCORD_REDIRECT_URI", "CLOUDFLARE_TUNNEL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    db.ZyStore(path).set_settings({
        "public_base_url": old, "discord_redirect_uri": old + CALLBACK if old else "", "tunnel_mode": mode,
    })
    monkeypatch.setenv("PUBLIC_BASE_URL", f" {PUBLIC}/ ")
    monkeypatch.setenv("DISCORD_REDIRECT_URI", f" {PUBLIC}{CALLBACK} ")
    monkeypatch.setenv("CLOUDFLARE_TUNNEL_TOKEN", "unit-test-token")
    store = db.ZyStore(path)
    expected = old if old == "https://keep.example.org" else PUBLIC
    assert store.get_setting("public_base_url") == expected
    assert store.get_setting("discord_redirect_uri") == expected + CALLBACK
    assert store.get_setting("tunnel_mode") == ("disabled" if mode == "disabled" else "named")
    assert store.get_setting("tunnel_token") == ""


@pytest.fixture
def domain(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "test-signing-secret")
    monkeypatch.setenv("GATEWAY_ADMIN_PORTAL_TOKEN", "test-private-entry")
    monkeypatch.setattr(gw, "PUBLIC_REQUIRE_PORTAL", True)
    monkeypatch.setattr(gw, "DOMAIN_SUFFIX", ".example.com")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "test-portal-signing-secret")
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setenv("GATEWAY_DB_PATH", str(tmp_path / "egg_relay.db"))
    monkeypatch.delenv("GATEWAY_PEER_URL", raising=False)
    monkeypatch.setattr(gw, "_LOGIN_FAILS", {})
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "")
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", True)
    store = db.ZyStore(tmp_path / "egg_relay.db")
    store.set_settings({
        "discord_client_id": "test-client", "discord_client_secret": "test-secret",
        "discord_redirect_uri": PUBLIC + CALLBACK, "public_base_url": PUBLIC,
    })
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    return store


@pytest.mark.parametrize(("base", "headers", "expected"), [
    (PUBLIC, CF, PUBLIC),
    ("http://charity.example.org", CF, PUBLIC),
    ("http://other.example.org", CF, PUBLIC),
    (LOCAL, {"CF-Ray": "tunnel-test"}, PUBLIC),
    ("http://testserver", {}, PUBLIC),
    (LOCAL, {}, LOCAL),
    ("http://localhost:3001", {}, "http://localhost:3001"),
])
def test_oauth_origin(domain, base, headers, expected):
    client = TestClient(gw.app, base_url=base, client=("127.0.0.1", 51000))
    response = client.get("/auth/discord/login", headers=headers, follow_redirects=False)
    assert response.status_code == 302
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["redirect_uri"] == [expected + CALLBACK]
    assert ("secure" in response.headers["set-cookie"].lower()) == (base.startswith("https:") or headers == CF)


def assert_console_paths_missing(client):
    for path in ("/upstream", "/upstream/", "/upstream/console", "/assets/app.js"):
        response = client.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("application/json"), path
        assert isinstance(response.json(), dict)


def test_public_entry_and_cookie_origin(domain):
    client = TestClient(gw.app, base_url=PUBLIC, headers=CF, client=("127.0.0.1", 51000))
    assert_console_paths_missing(client)
    for path in ("/login", "/admin"):
        assert client.get(path, follow_redirects=False).status_code == 404
    credentials = {"password": "test-password"}
    assert client.post("/__gateway/login", json=credentials).status_code == 404
    assert client.get("/portal-test-private-entry").status_code == 200
    resp = client.post("/__gateway/login", json={**credentials, "portal": "test-private-entry"})
    assert resp.status_code == 200
    cookies = resp.headers.get_list("set-cookie")
    assert {"gw_admin", "gw_csrf"} <= set(resp.cookies)
    assert all("secure" in cookie.lower() and "domain=" not in cookie.lower() for cookie in cookies)
    assert client.get("/admin").status_code == 200
    assert_console_paths_missing(client)
    csrf = {"X-CSRF-Token": client.cookies["gw_csrf"]}
    for origin in ("https://other.example.org", "http://charity.example.org", PUBLIC + ":8443"):
        assert client.post("/__gateway/logout", headers={**csrf, "Origin": origin}).status_code == 403
    assert client.post("/__gateway/logout", headers={**csrf, "Origin": PUBLIC}).status_code == 200
    assert client.get("/admin", follow_redirects=False).status_code == 404
    local = TestClient(gw.app, base_url=LOCAL, client=("127.0.0.1", 51001))
    assert local.get("/login").status_code == 200
    assert_console_paths_missing(local)


def test_only_configured_admin_subdomain_exempt(domain, monkeypatch):
    monkeypatch.setattr(gw, "ADMIN_SLUG", "admin")
    monkeypatch.setattr(gw, "DOMAIN_SUFFIX", ".charity.example.org")
    client = TestClient(gw.app, headers=CF)
    assert client.get("https://admin.charity.example.org/login").status_code == 200
    assert client.get(PUBLIC + "/login").status_code == 404


def test_linux_launchers_use_lf():
    scripts = Path(__file__).resolve().parents[3] / "scripts" / "linux"
    assert (scripts / "run_stack.sh").is_file()
    for path in scripts.glob("*.sh"):
        assert b"\r" not in path.read_bytes(), path.name


def test_public_domain_ssh_sso_ticket_opens_https_admin_without_exposing_probe(domain):
    import json

    t_path = db.default_db_path().parent / ".ssh_sso_ticket.json"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    ticket = secrets.token_urlsafe(32)
    t_path.write_text(json.dumps({"ticket": ticket, "exp": time.time() + 45}), encoding="utf-8")

    client = TestClient(gw.app, base_url=PUBLIC, headers=CF, client=("127.0.0.1", 51000))
    # Bogus probe gets 404 AND does not burn the real pending SSH SSO ticket
    assert client.get("/__zy/admin/ssh-sso", follow_redirects=False).status_code == 404
    assert client.get("/__zy/admin/ssh-sso?t=" + "a" * 32, follow_redirects=False).status_code == 404
    assert t_path.is_file()

    # Valid ticket on https://charity.example.org issues Secure gw_admin cookie & lands on https://charity.example.org/admin
    r_ok = client.get(f"/__zy/admin/ssh-sso?t={ticket}", follow_redirects=False)
    assert r_ok.status_code == 302
    assert r_ok.headers["location"] == "/admin"
    cookies = r_ok.headers.get_list("set-cookie")
    assert any("gw_admin=" in c and "secure" in c.lower() for c in cookies)
    assert not t_path.exists()
    assert client.get("/admin").status_code == 200

    # Replaying consumed ticket returns 404 on public domain
    client2 = TestClient(gw.app, base_url=PUBLIC, headers=CF, client=("127.0.0.1", 51000))
    assert client2.get(f"/__zy/admin/ssh-sso?t={ticket}", follow_redirects=False).status_code == 404


PRODUCTION = "https://yunmaomao.org"
DID = "123456789012345678"
SESSION = "/__zy/admin/auth/session"
WS = "/__zy/admin/weblogin/ws"

# Keep these lists independent of the guard's own prefix tables.
GATED = (
    "/admin", "/admin/zy", "/admin/unknown", "/__zy/admin", SESSION, WS,
    "/__zy/admin/accounts/sync-by-token", "/__gateway", "/__gateway/slug",
    "/api/token", "/api/token/", "/api/token/not-an-id/toggle", "/auth/discord/admin-bind",
)
PERMANENT = (
    "/login", "/login/", "/login/extra", "/__gateway/login", "/__gateway/my-quota",
    "/portal-test-private-entry", "/portal-test-private-entry/login", "/__zy/admin/ssh-sso",
    "/__zy/admin/auth/public-options", "/__zy/admin/auth/2fa/totp",
    "/__zy/admin/auth/passkey/login/options", "/__zy/admin/auth/passkey/login/verify",
    "/__zy/admin/auth/bridge-redeem", "/auth/discord/admin-login", "/auth/discord/admin-callback",
    "/upstream", "/upstream/", "/upstream/console", "/quota", "/logs", "/slug", "/admin-legacy", "/my",
)


@pytest.fixture(params=[PRODUCTION, PUBLIC])
def split_domain(domain, request, monkeypatch):
    origin = request.param
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin." + urlsplit(origin).hostname)
    domain.set_settings({"public_base_url": origin, "admin_discord_id": DID,
                         "admin_totp_secret_enc": token_crypto.encrypt_secret("A"*32, aad=auth.TOTP_AAD)})
    domain.issue_or_get_discord_key(discord_id=DID, username="admin")
    return origin


def state4_cookies(store, **overrides):
    browser = secrets.token_urlsafe(32)
    sv = int(store.get_discord_user(DID)["session_ver"])
    ver = int(store.get_setting("admin_sessions_ver"))
    fields = dict(discord_id=DID, portal_session_ver=sv, source="portal_totp",
                  browser_bind_hash=auth.token_hash(browser))
    lease = store.create_admin_unlock_lease(ver, **{**fields, **overrides})
    token = auth.sign(gw._admin_secret(), "session", int(time.time()) + 3600, uid=1, mfa=1, ver=ver,
                      lease_id=lease["lease_id"], write_epoch=lease["write_epoch"])
    return dict(zy_browser_id=browser, zy_portal_session=discord_auth.issue_portal_session(DID, session_ver=sv),
                gw_admin=token, gw_csrf=gw._csrf_token_for(token))


async def assert_hidden(origin, cookies, paths):
    """Drive the app before routing. A body read or a WS accept is already a failure."""
    host = urlsplit(origin).hostname
    headers = [(b"host", host.encode()), (b"content-type", b"application/json")]
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))

    async def unread():
        pytest.fail("The guard must decide before reading the request")

    async def capture(event):
        events.append(event)

    expected = JSONResponse({"error": "not found"}, status_code=404)
    for path in paths:
        for protocol in ("GET", "POST", "WS"):
            events = []
            ws = protocol == "WS"
            scope = dict(type="websocket" if ws else "http", path=path, query_string=b"",
                         scheme="wss" if ws else "https", headers=headers, client=("127.0.0.1", 51001))
            if not ws:
                scope["method"] = protocol
            await gw.app(scope, unread, capture)
            if ws:
                assert events == [{"type": "websocket.close", "code": 1008}], (origin, path)
            else:
                start, body = events
                assert start["status"] == 404 and body["body"] == expected.body, (origin, protocol, path)
                assert not any(k == b"set-cookie" for k, _ in start["headers"])
                assert start["headers"] == expected.raw_headers, path


@pytest.mark.parametrize("state", ["anonymous", "member", "banned", "locked", "unlocked"])
def test_public_guard_four_states(domain, split_domain, state):
    cookies = state4_cookies(domain)
    if state == "anonymous":
        cookies.clear()
    elif state == "member":
        # Even a real, matching lease must stop working when the administrator changes.
        domain.set_settings({"admin_discord_id": "123456789012345679"})
    elif state == "banned":
        domain.update_discord_user(DID, {"is_banned": True})
    elif state == "locked":
        cookies.pop("gw_admin")
        cookies.pop("gw_csrf")

    www = split_domain.replace("https://", "https://www.")
    asyncio.run(assert_hidden(www, cookies, GATED + PERMANENT))
    if state != "unlocked":
        asyncio.run(assert_hidden(split_domain, cookies, GATED + PERMANENT))
        return

    asyncio.run(assert_hidden(split_domain, cookies, PERMANENT))
    client = TestClient(gw.app, base_url=split_domain, cookies=cookies, follow_redirects=False)
    for path in ("/admin", "/admin/zy", SESSION, "/__gateway/slug", "/api/token/"):
        assert client.get(path).status_code == 200, path
    assert client.get("/auth/discord/admin-bind").status_code == 428  # Requires step-up.
    with client.websocket_connect(split_domain.replace("https:", "wss:") + WS) as socket:
        assert socket.receive()["code"] == 4410  # Retired endpoint accepts authorized handshakes.


@pytest.mark.parametrize("invalid", ["revoked", "expired", "wrong-browser", "emergency", "empty-id",
                                     "zero-version", "stale-session", "no-2fa"])
def test_signed_session_requires_current_portal_lease(domain, split_domain, invalid, monkeypatch):
    overrides = {"emergency": {"source": "password"}, "empty-id": {"discord_id": ""},
                 "zero-version": {"portal_session_ver": 0}}
    cookies = state4_cookies(domain, **overrides.get(invalid, {}))
    if invalid == "revoked":
        assert domain.revoke_admin_unlock_leases(browser_bind_hash=auth.token_hash(cookies["zy_browser_id"])) == 1
    elif invalid == "expired":
        later = time.time() + 1801
        monkeypatch.setattr(time, "time", lambda: later)
    elif invalid == "wrong-browser":
        cookies["zy_browser_id"] = secrets.token_urlsafe(32)
    elif invalid == "stale-session":
        cookies["zy_portal_session"] = discord_auth.issue_portal_session(DID, session_ver=99)
    elif invalid == "no-2fa":
        domain.set_settings({"admin_totp_secret_enc": ""})
    asyncio.run(assert_hidden(split_domain, cookies, (SESSION, WS)))


def test_anonymous_guard_never_opens_store_or_calls_primary(domain, split_domain, monkeypatch):
    cookies = state4_cookies(domain)

    def unexpected(*args, **kwargs):
        pytest.fail("Anonymous requests must be rejected in memory")

    monkeypatch.setattr(db, "get_store", unexpected)
    monkeypatch.setattr(domain, "_connect", unexpected)
    monkeypatch.setattr(domain.peer, "admin_auth_rpc", unexpected)
    asyncio.run(assert_hidden(split_domain, {}, GATED + PERMANENT))
    for name in ("zy_browser_id", "zy_portal_session", "gw_admin"):
        incomplete = cookies.copy()
        del incomplete[name]
        asyncio.run(assert_hidden(split_domain, incomplete, (SESSION,)))
        asyncio.run(assert_hidden(split_domain, {**cookies, name: cookies[name] + "x"}, (SESSION,)))


def test_non_admin_paths_skip_session_check(domain, split_domain, monkeypatch):
    cookies = state4_cookies(domain)
    # /me can independently verify a portal lease. Do not supply one here.
    monkeypatch.setattr(domain, "has_complete_upstream_caps", lambda: True)
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"object": "list", "data": []})
    ))
    monkeypatch.setattr(gw, "_client", upstream)
    check = AsyncMock(wraps=auth.check_session)
    rpc = AsyncMock(wraps=domain.peer.admin_auth_rpc)
    monkeypatch.setattr(auth, "check_session", check)
    monkeypatch.setattr(domain.peer, "admin_auth_rpc", rpc)
    client = TestClient(gw.app, base_url=split_domain, cookies=cookies, follow_redirects=False)
    try:
        for path in ("/", "/portal", "/api/portal/gate", "/api/portal/me", "/v1/models", "/v1beta/models",
                     "/terms", "/privacy", "/health", "/healthz"):
            response = client.get(path)
            assert "gw_admin=" in response.request.headers["cookie"]
            check.assert_not_called()
            rpc.assert_not_called()
    finally:
        asyncio.run(upstream.aclose())


def test_state4_caches_single_authoritative_verdict(domain, split_domain, monkeypatch):
    cookies = state4_cookies(domain)
    claims = auth.read_token(gw._admin_secret(), cookies["gw_admin"], "session")
    lease = domain.get_admin_unlock_lease(claims["lease_id"])
    rpc = AsyncMock(wraps=domain.peer.admin_auth_rpc)
    check = AsyncMock(wraps=auth.check_session)
    monkeypatch.setattr(domain.peer, "admin_auth_rpc", rpc)
    monkeypatch.setattr(auth, "check_session", check)
    state = {}

    async def capture_state(scope, receive, send):
        await gw.app(scope, receive, send)
        state.update(scope["state"])

    client = TestClient(capture_state, base_url=split_domain, cookies=cookies)
    response = client.get(SESSION)
    assert response.status_code == 200
    rpc.assert_awaited_once()
    assert rpc.await_args.args[0] == "verify_portal_admin"
    check.assert_not_called()
    assert state["public_state4_ok"] is True
    assert state["admin_lease"] == lease
    assert state["admin_methods"] == ["totp"]
    assert state["discord_bound"] is True
    assert state["browser_bind_hash"] == auth.token_hash(cookies["zy_browser_id"])


@pytest.mark.parametrize("enabled", [True, False])
def test_edge_check_is_isolated(domain, monkeypatch, enabled):
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", enabled)

    def unexpected(*args, **kwargs):
        pytest.fail("Edge self-check touched live authentication state")

    monkeypatch.setattr(domain, "_connect", unexpected)
    monkeypatch.setattr(domain.peer, "admin_auth_rpc", unexpected)
    monkeypatch.setattr(gw, "_admin_secret", unexpected)
    monkeypatch.setattr(gw._admin_auth, "verify_public_state4", unexpected)
    report = asyncio.run(gw.run_edge_check())
    assert report["ok"] and all(row["ok"] for row in report["checks"])
    actual = {(row["state"], row["protocol"]): row["status"] for row in report["checks"]
              if row["host"] == "yunmaomao.org" and row["path"] == "/admin/zy"}
    for state in range(1, 5):
        allowed = state == 4 and enabled
        assert actual[state, "http"] == (200 if allowed else 404)
        assert actual[state, "websocket"] == (101 if allowed else 1008)


def test_rollback_hides_even_live_state4(domain, split_domain, monkeypatch):
    cookies = state4_cookies(domain)
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", False)
    verify = AsyncMock(return_value=True)
    monkeypatch.setattr(gw._admin_auth, "verify_public_state4", verify)
    asyncio.run(assert_hidden(split_domain, cookies, GATED + PERMANENT))
    verify.assert_not_called()


def test_docs_disabled_on_all_hosts(domain, split_domain):
    for origin in (split_domain, "https://" + gw.GATEWAY_ADMIN_HOST, LOCAL):
        client = TestClient(gw.app, base_url=origin, follow_redirects=False)
        for path in ("/openapi.json", "/docs", "/redoc"):
            assert client.get(path).status_code == 404, (origin, path)


def test_local_login_bat_callback_origin(domain, split_domain, monkeypatch):
    monkeypatch.setattr(local_login_script, "issue_sync_token", lambda **kw: {"token": "test-only"})
    public = TestClient(gw.app, base_url=split_domain, cookies=state4_cookies(domain))
    local = TestClient(gw.app, base_url=LOCAL, client=("127.0.0.1", 51001))
    assert local.post("/__gateway/login", json={"password": "test-password"}).json()["requires_2fa"]
    assert local.post("/__zy/admin/auth/2fa/totp", json={"code": auth.totp_code("A"*32)}).status_code == 200
    for client, expected in ((public, "https://" + gw.GATEWAY_ADMIN_HOST), (local, LOCAL)):
        response = client.get("/__zy/admin/accounts/local-login-bat")
        assert response.status_code == 200
        payload = "".join(line[6:] for line in response.text.splitlines() if line.startswith("::B64:"))
        script = base64.b64decode(payload, validate=True).decode("utf-8-sig")
        assert f"$GatewayUrl = '{expected}'" in script.splitlines()
        assert "/__zy/admin/accounts/sync-by-token" in script
