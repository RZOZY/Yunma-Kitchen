"""Production-domain settings, local forwarding and public entry policy."""

import asyncio
import base64
import secrets
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from gateway import gateway as gw
from gateway.zy import admin_auth as auth, db, discord_auth, local_login_script, token_crypto
from gateway.zy._db.admin_settings import ADMIN_SESSION_LEASE_SECONDS

PUBLIC = "https://charity.example.org"
PRODUCTION = "https://yunmaomao.org"
CALLBACK = "/auth/discord/callback"
LOCAL = "http://127.0.0.1:3001"
MISSING = b'{"error":"not found"}'
SECURITY_HEADERS = {
    b"x-content-type-options": b"nosniff",
    b"referrer-policy": b"no-referrer",
    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
}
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
    monkeypatch.delenv("GATEWAY_PEER_HOSTS", raising=False)
    monkeypatch.delenv("GATEWAY_ALLOW_UNLISTED_HOSTS", raising=False)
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
    (LOCAL, {}, LOCAL),
    ("http://localhost:3001", {}, "http://localhost:3001"),
])
def test_oauth_origin(domain, base, headers, expected):
    client = TestClient(gw.app, base_url=base, client=("127.0.0.1", 51000))
    response = client.get("/auth/discord/login", headers=headers, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["cache-control"] == "no-store"
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["redirect_uri"] == [expected + CALLBACK]
    https = base.startswith("https:") or headers == CF
    assert ("secure" in response.headers["set-cookie"].lower()) == https
    assert response.headers.get("strict-transport-security") == ("max-age=31536000" if https else None)


def assert_console_paths_missing(client):
    for path in ("/upstream", "/upstream/", "/upstream/console", "/assets/app.js"):
        response = client.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("application/json"), path
        assert isinstance(response.json(), dict)


def test_public_entry_and_cookie_origin(domain, monkeypatch):
    client = TestClient(gw.app, base_url=PUBLIC, headers=CF, client=("127.0.0.1", 51000))
    assert_console_paths_missing(client)
    for path in ("/login", "/admin"):
        assert client.get(path, follow_redirects=False).status_code == 404
    credentials = {"password": "test-password"}
    assert client.post("/__gateway/login", json=credentials).status_code == 404
    assert client.get("/portal-test-private-entry").status_code == 404
    assert client.post("/__gateway/login", json={**credentials, "portal": "test-private-entry"}).status_code == 404

    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin.charity.example.org")
    admin = "https://" + gw.GATEWAY_ADMIN_HOST
    client = TestClient(gw.app, base_url=admin, headers=CF, client=("127.0.0.1", 51000))
    assert_redirect(client.get("/", follow_redirects=False), "/login")
    assert client.get("/portal-test-private-entry").status_code == 200
    resp = client.post("/__gateway/login", json={**credentials, "portal": "test-private-entry"})
    assert resp.status_code == 200
    cookies = resp.headers.get_list("set-cookie")
    assert {"gw_admin", "gw_csrf"} <= set(resp.cookies)
    assert all("secure" in cookie.lower() and "domain=" not in cookie.lower()
               for cookie in cookies if cookie.startswith(("gw_admin=", "gw_csrf=")))
    assert_redirect(client.get("/portal-test-private-entry", follow_redirects=False), "/admin")
    assert_redirect(client.get("/", follow_redirects=False), "/admin")
    assert client.get("/admin").status_code == 200
    assert_console_paths_missing(client)
    csrf = {"X-CSRF-Token": client.cookies["gw_csrf"]}
    for origin in ("https://other.example.org", PUBLIC, "http://admin.charity.example.org", admin + ":8443"):
        assert client.post("/__gateway/logout", headers={**csrf, "Origin": origin}).status_code == 403
    assert client.post("/__gateway/logout", headers={**csrf, "Origin": admin}).status_code == 200
    assert_redirect(client.get("/admin", follow_redirects=False), "/login")
    local = TestClient(gw.app, base_url=LOCAL, client=("127.0.0.1", 51001))
    assert local.get("/login").status_code == 200
    assert_console_paths_missing(local)


def test_only_configured_admin_subdomain_exempt(domain, monkeypatch):
    monkeypatch.setattr(gw, "ADMIN_SLUG", "admin")
    monkeypatch.setattr(gw, "DOMAIN_SUFFIX", ".charity.example.org")
    client = TestClient(gw.app, headers=CF)
    assert client.get("https://admin.charity.example.org/login").status_code == 200
    assert client.get(PUBLIC + "/login").status_code == 404


@pytest.mark.parametrize("require_portal", [True, False])
def test_daily_slug_only_opens_community_entry(domain, monkeypatch, require_portal):
    monkeypatch.setattr(gw, "DOMAIN_SUFFIX", ".charity.example.org")
    monkeypatch.setattr(gw, "ADMIN_SLUG", "admin")
    monkeypatch.setattr(gw, "_allowed_slug", lambda: "today")
    monkeypatch.setattr(gw, "PUBLIC_REQUIRE_PORTAL", require_portal)
    monkeypatch.setattr(gw, "_client", AsyncMock())
    client = TestClient(gw.app, base_url="https://today.charity.example.org", follow_redirects=False)
    assert client.get("/").status_code == 200
    assert client.get("/portal").status_code == 200
    assert client.get("/v1/models").status_code == 401
    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)
    client.cookies.set("gw_admin", "present")
    assert client.get("/").status_code == 200
    assert client.get("/login").status_code == 404
    assert client.get("https://today.charity.example.org./login").status_code == 404
    assert client.get("/portal-test-private-entry/login").status_code == 404
    assert client.post("/__gateway/login", json={
        "password": "test-password", "portal": "test-private-entry",
    }).status_code == 404


def test_static_public_host_wins_over_admin_alias(domain, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", urlsplit(PRODUCTION).hostname)
    client = TestClient(gw.app, base_url=PRODUCTION, follow_redirects=False)
    assert client.get("/").status_code == 200
    assert_missing(client.get("/login"))
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", urlsplit(PUBLIC).hostname)
    assert client.get(PUBLIC + "/login").status_code == 200


def test_linux_launchers_use_lf():
    scripts = Path(__file__).resolve().parents[3] / "scripts" / "linux"
    assert (scripts / "run_stack.sh").is_file()
    for path in scripts.glob("*.sh"):
        assert b"\r" not in path.read_bytes(), path.name


def assert_redirect(response, location):
    assert response.status_code == 302
    assert response.headers["location"] == location
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("admin", [LOCAL, "https://admin.charity.example.org"])
def test_ssh_sso_ticket_hidden_on_public_and_single_use_on_admin(domain, monkeypatch, admin):
    import json

    t_path = db.default_db_path().parent / ".ssh_sso_ticket.json"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    ticket = secrets.token_urlsafe(32)
    t_path.write_text(json.dumps({"ticket": ticket, "exp": time.time() + 45}), encoding="utf-8")

    client = TestClient(gw.app, base_url=PUBLIC, headers=CF, client=("127.0.0.1", 51000))
    path = "/__zy/admin/ssh-sso"
    for suffix in ("", "?t=" + "a" * 32, "?t=" + ticket):
        assert_missing(client.get(path + suffix, follow_redirects=False))
    assert t_path.is_file()

    if admin != LOCAL:
        monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", urlsplit(admin).hostname)
    client = TestClient(gw.app, base_url=admin, follow_redirects=False)
    assert_redirect(client.get(path), "/login")
    r_ok = client.get(f"{path}?t={ticket}")
    assert_redirect(r_ok, "/admin")
    cookies = r_ok.headers.get_list("set-cookie")
    assert any(c.startswith("gw_admin=") and ("secure" in c.lower()) == (admin != LOCAL) for c in cookies)
    assert not t_path.exists()
    assert client.get("/admin").status_code == 200

    client.cookies.clear()
    assert_redirect(client.get(f"{path}?t={ticket}"), "/login")
    assert "gw_admin" not in client.cookies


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
def main_domain(domain, request):
    origin = request.param
    domain.set_settings({"public_base_url": origin, "admin_discord_id": DID,
                         "admin_totp_secret_enc": token_crypto.encrypt_secret("A"*32, aad=auth.TOTP_AAD)})
    domain.issue_or_get_discord_key(discord_id=DID, username="admin")
    return origin


@pytest.fixture
def split_domain(main_domain, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin." + urlsplit(main_domain).hostname)
    return main_domain


def state4_cookies(store, **overrides):
    browser = secrets.token_urlsafe(32)
    sv = int(store.get_discord_user(DID)["session_ver"])
    ver = int(store.get_setting("admin_sessions_ver"))
    fields = dict(discord_id=DID, portal_session_ver=sv, source="portal_totp",
                  browser_bind_hash=auth.token_hash(browser))
    lease = store.create_admin_unlock_lease(ver, **{**fields, **overrides})
    cookie_ttl = ADMIN_SESSION_LEASE_SECONDS + 3600
    token = auth.sign(gw._admin_secret(), "session", int(time.time()) + cookie_ttl, uid=1, mfa=1, ver=ver,
                      lease_id=lease["lease_id"], write_epoch=lease["write_epoch"])
    portal = discord_auth.issue_portal_session(DID, session_ver=sv, ttl_seconds=cookie_ttl)
    return dict(zy_browser_id=browser, zy_portal_session=portal,
                gw_admin=token, gw_csrf=gw._csrf_token_for(token))


def assert_missing(response):
    assert response.status_code == 404
    assert response.content == MISSING and len(response.content) == 21
    assert response.headers["content-length"] == "21"
    assert "set-cookie" not in response.headers
    assert "content-security-policy" not in response.headers
    assert "cross-origin-opener-policy" not in response.headers
    assert all(key == key.lower() for key, _ in response.headers.raw)
    for key, value in SECURITY_HEADERS.items():
        assert (key, value) in response.headers.raw


async def assert_hidden(origin, cookies, paths, *, protocols=("GET", "POST", "WS"), extra_headers=None):
    """Drive the app before routing. A body read or a WS accept is already a failure."""
    url = urlsplit(origin)
    headers = [(b"host", url.netloc.encode()), (b"content-type", b"application/json")]
    headers.extend((k.lower().encode(), v.encode()) for k, v in (extra_headers or {}).items())
    if cookies:
        headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()))

    async def unread():
        pytest.fail("The guard must decide before reading the request")

    async def capture(event):
        events.append(event)

    # Use a real catch-all response on a listed host, including the outer middleware.
    transport = httpx.ASGITransport(app=gw.app, client=("127.0.0.1", 51001))
    async with httpx.AsyncClient(transport=transport) as client:
        expected = await client.get(f"{url.scheme}://yunmaomao.org/not-a-route", headers=extra_headers)
    assert_missing(expected)
    if url.scheme == "https":
        assert (b"strict-transport-security", b"max-age=31536000") in expected.headers.raw
    for path in paths:
        for protocol in protocols:
            events = []
            ws = protocol == "WS"
            scope = dict(type="websocket" if ws else "http", path=path, query_string=b"",
                         scheme=url.scheme.replace("http", "ws") if ws else url.scheme,
                         headers=headers, client=("127.0.0.1", 51001))
            if not ws:
                scope["method"] = protocol
            await gw.app(scope, unread, capture)
            assert "browser_bind_hash" not in scope.get("state", {}), (origin, protocol, path)
            if ws:
                assert events == [{"type": "websocket.close", "code": 1008}], (origin, path)
            else:
                start, body = events
                assert start["status"] == 404 and body["body"] == MISSING, (origin, protocol, path)
                assert start["headers"] == expected.headers.raw, (origin, protocol, path)


@pytest.mark.parametrize("origin,headers", [
    ("http://other.example.org", CF),
    ("https://admin.charity.example.org", {}),
    ("https://192.0.2.7", {}),
    ("http://192.168.1.50:3001", {}),
    ("https://[2001:db8::7]", {}),
    (LOCAL, {"CF-Ray": "tunnel-test"}),
    ("https://localhost", {"CF-Connecting-IP": "203.0.113.72"}),
    ("http://testserver", {}),
])
def test_unlisted_hosts_fail_closed(domain, origin, headers):
    asyncio.run(assert_hidden(origin, {}, ("/auth/discord/login", "/healthz", "/v1/models", WS),
                              extra_headers=headers))


@pytest.mark.parametrize("origin,headers", [
    (LOCAL, {"CF-Ray": "spoof"}),
    ("https://localhost", {"CF-Connecting-IP": "203.0.113.72"}),
    ("https://192.0.2.7", {"CF-Ray": "spoof"}),
    ("https://[2001:db8::7]", {"CF-Connecting-IP": "203.0.113.72"}),
    ("https://old.trycloudflare.com", {}),
])
def test_host_denials_precede_unlisted_and_configured_aliases(domain, monkeypatch, origin, headers):
    monkeypatch.setenv("GATEWAY_ALLOW_UNLISTED_HOSTS", "1")
    monkeypatch.setattr(gw, "_quick_host", lambda: "active.trycloudflare.com")
    host = urlsplit(origin).hostname
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", host)
    asyncio.run(assert_hidden(origin, {}, ("/healthz", "/v1/models"), extra_headers=headers))
    monkeypatch.setenv("GATEWAY_PEER_HOSTS", host)
    authenticate = Mock(return_value=False)
    monkeypatch.setattr(domain.peer, "authenticate", authenticate)
    asyncio.run(assert_hidden(origin, {}, ("/__zy/peer/status",), extra_headers=headers))
    authenticate.assert_not_called()


def test_static_public_hosts_win_over_peer_aliases(domain, monkeypatch):
    monkeypatch.setenv("GATEWAY_PEER_URL", PRODUCTION + ":8443")
    monkeypatch.setenv("GATEWAY_PEER_HOSTS", "www.yunmaomao.org")
    authenticate = Mock(return_value=False)
    monkeypatch.setattr(domain.peer, "authenticate", authenticate)
    for origin in (PRODUCTION, "https://www.yunmaomao.org"):
        client = TestClient(gw.app, base_url=origin, follow_redirects=False)
        assert client.get("/healthz").status_code == 200
        assert_missing(client.get("/__zy/peer/status"))
    authenticate.assert_not_called()


def test_quick_tunnel_requires_current_host_even_when_unlisted_enabled(domain, monkeypatch):
    monkeypatch.setenv("GATEWAY_ALLOW_UNLISTED_HOSTS", "1")
    monkeypatch.setattr(gw, "_quick_host", lambda: "active.trycloudflare.com")
    client = TestClient(gw.app, base_url="https://active.trycloudflare.com")
    assert client.get("/healthz").status_code == 200
    monkeypatch.setattr(gw, "_quick_host", lambda: "")
    assert_missing(client.get("/healthz"))


@pytest.mark.parametrize("origin", [
    "https://peer-jp.yunmaomao.org", "https://peer-1.charity.example.org",
    "https://configured.example.org", "https://replica.example.org",
])
def test_peer_only_allows_http_get_post_under_peer_prefix(domain, origin, monkeypatch):
    monkeypatch.setenv("GATEWAY_PEER_URL", "https://configured.example.org:8443")
    monkeypatch.setenv("GATEWAY_PEER_HOSTS", "first.example.org, replica.example.org")
    authenticate = Mock(return_value=False)
    monkeypatch.setattr(domain.peer, "authenticate", authenticate)
    asyncio.run(assert_hidden(origin, {}, ("/", "/healthz", "/v1/models", "/__zy/peer", "/__zy/peerish/status")))
    asyncio.run(assert_hidden(origin, {}, ("/__zy/peer/status", "/__zy/peer/admin-auth-rpc"),
                              protocols=("HEAD", "PUT", "PATCH", "DELETE", "OPTIONS", "WS")))
    authenticate.assert_not_called()

    # Only the two allowed requests should reach peer authentication.
    client = TestClient(gw.app, base_url=origin, follow_redirects=False)
    baseline = client.get(PUBLIC + "/not-a-route")
    assert_missing(baseline)
    for method, path in (("GET", "/__zy/peer/status"), ("POST", "/__zy/peer/admin-auth-rpc")):
        response = client.request(method, path)
        assert_missing(response)
        assert response.headers.raw == baseline.headers.raw
        authenticate.assert_called_once()
        assert authenticate.call_args.args[1:] == (path, b"", method)
        authenticate.reset_mock()


def test_public_host_blocks_peer_prefix_even_when_unlocked(domain, main_domain):
    asyncio.run(assert_hidden(main_domain, state4_cookies(domain),
                              ("/__zy/peer", "/__zy/peer/status", "/__zy/peerish", "/__zy/peer/admin-auth-rpc")))


PORTAL_ADMIN = "/api/portal/admin"
PORTAL_PATHS = tuple(PORTAL_ADMIN + suffix for suffix in (
    "", "/", "/unlock/totp", "/unlock/passkey/options", "/unlock/passkey/verify", "/bridge", "/lock",
))


@pytest.mark.parametrize("state", ["anonymous", "member", "banned", "stale", "www"])
def test_portal_admin_hidden_before_lease(domain, main_domain, state):
    cookies = {}
    if state == "member":
        domain.set_settings({"admin_discord_id": "123456789012345679"})
    elif state == "banned":
        domain.update_discord_user(DID, {"is_banned": True})
    elif state == "www":
        main_domain = main_domain.replace("https://", "https://www.")
    if state != "anonymous":
        sv = int(domain.get_discord_user(DID)["session_ver"])
        if state == "stale":
            sv += 1
        cookies["zy_portal_session"] = discord_auth.issue_portal_session(DID, session_ver=sv)
    asyncio.run(assert_hidden(main_domain, cookies, PORTAL_PATHS))


def test_single_main_domain_admin_unlock_bridge_lock(domain, main_domain, monkeypatch):
    assert gw.GATEWAY_ADMIN_HOST == ""
    monkeypatch.setattr(domain, "has_complete_upstream_caps", lambda: True)
    sv = int(domain.get_discord_user(DID)["session_ver"])
    cookies = {"zy_portal_session": discord_auth.issue_portal_session(DID, session_ver=sv)}
    asyncio.run(assert_hidden(main_domain, cookies, PORTAL_PATHS, protocols=("WS",)))
    client = TestClient(gw.app, base_url=main_domain, cookies=cookies, follow_redirects=False,
                        headers={"Origin": main_domain})
    me = client.get("/api/portal/me")
    assert me.status_code == 200
    assert me.json()["admin_terminal"]["admin_login_url"] == ""
    browser, = [c for c in me.headers.get_list("set-cookie") if c.startswith("zy_browser_id=")]
    assert "secure" in browser.lower() and "domain=" not in browser.lower()
    assert_missing(client.get(SESSION))
    unlocked = client.post(PORTAL_ADMIN + "/unlock/totp", json={"code": auth.totp_code("A" * 32)})
    assert unlocked.status_code == 200 and unlocked.json()["same_origin_admin"] is True
    assert client.get(SESSION).status_code == 200
    bridge = client.post(PORTAL_ADMIN + "/bridge", json={"target_tab": "accounts"})
    assert bridge.status_code == 200
    assert bridge.json()["bridge_url"] == "/admin/zy?tab=accounts"
    assert client.post(PORTAL_ADMIN + "/lock", json={}).status_code == 200
    assert_missing(client.get(SESSION))


def test_loopback_public_base_url_falls_back_to_production_domain(domain, monkeypatch):
    assert gw.GATEWAY_ADMIN_HOST == ""
    monkeypatch.setattr(domain, "has_complete_upstream_caps", lambda: True)
    domain.set_settings({
        "public_base_url": "http://127.0.0.1:18301",
        "admin_discord_id": DID,
        "admin_totp_secret_enc": token_crypto.encrypt_secret("A" * 32, aad=auth.TOTP_AAD),
    })
    domain.issue_or_get_discord_key(discord_id=DID, username="admin")
    req = auth.HTTPConnection({
        "type": "http", "scheme": "https", "method": "GET", "path": "/",
        "raw_path": b"/", "query_string": b"", "headers": [(b"host", b"yunmaomao.org")],
        "client": ("127.0.0.1", 51001), "server": ("yunmaomao.org", 443),
    })
    assert gw.app.state.admin_auth.domains(req) == ("yunmaomao.org", "", PRODUCTION, "")
    sv = int(domain.get_discord_user(DID)["session_ver"])
    cookies = {"zy_portal_session": discord_auth.issue_portal_session(DID, session_ver=sv)}
    client = TestClient(gw.app, base_url=PRODUCTION, cookies=cookies, follow_redirects=False,
                        headers={"Origin": PRODUCTION})
    assert client.get("/api/portal/me").status_code == 200
    unlocked = client.post(PORTAL_ADMIN + "/unlock/totp", json={"code": auth.totp_code("A" * 32)})
    assert unlocked.status_code == 200 and unlocked.json()["same_origin_admin"] is True
    assert client.get(SESSION).status_code == 200
    portal_bridge = client.get("/auth/portal-bridge")
    assert portal_bridge.status_code == 302 and portal_bridge.headers["location"] == "/portal"

    # Non-loopback custom public_base_url must remain strictly matched without fallback.
    domain.set_settings({"public_base_url": PUBLIC})
    assert gw.app.state.admin_auth.domains(req) == ("", "", "", "")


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
        later = time.time() + ADMIN_SESSION_LEASE_SECONDS + 1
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
        for path in ("/", "/portal", "/api/portal/gate", "/v1/models", "/v1beta/models",
                     "/terms", "/privacy", "/health", "/healthz"):
            response = client.get(path)
            assert "gw_admin=" in response.request.headers["cookie"]
            check.assert_not_called()
            rpc.assert_not_called()

        member_id = "123456789012345679"
        domain.issue_or_get_discord_key(discord_id=member_id, username="member")
        sv = int(domain.get_discord_user(member_id)["session_ver"])
        member = TestClient(gw.app, base_url=split_domain, cookies={
            "zy_browser_id": secrets.token_urlsafe(32),
            "zy_portal_session": discord_auth.issue_portal_session(member_id, session_ver=sv),
        })
        me = member.get("/api/portal/me")
        assert me.status_code == 200 and me.json()["user"]["is_admin"] is False
        check.assert_not_called()
        rpc.assert_not_called()

        # Without PORTAL_LEASE, only an admin gets a read-only trusted-browser lookup.
        me = client.get("/api/portal/me")
        assert me.status_code == 200 and me.json()["user"]["is_admin"] is True
        check.assert_not_called()
        rpc.assert_called_once()
        rpc.assert_awaited_once()
        action, payload = rpc.await_args.args
        assert action == "verify_portal_admin"
        assert payload["touch"] is False
        assert payload["allow_trusted_browser"] is True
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


@pytest.mark.parametrize("split", [False, True])
def test_local_login_bat_callback_origin(domain, main_domain, split, monkeypatch):
    if split:
        monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin." + urlsplit(main_domain).hostname)
    monkeypatch.setattr(local_login_script, "issue_sync_token", lambda **kw: {"token": "test-only"})
    public = TestClient(gw.app, base_url=main_domain, cookies=state4_cookies(domain))
    local = TestClient(gw.app, base_url=LOCAL, client=("127.0.0.1", 51001))
    assert local.post("/__gateway/login", json={"password": "test-password"}).json()["requires_2fa"]
    assert local.post("/__zy/admin/auth/2fa/totp", json={"code": auth.totp_code("A"*32)}).status_code == 200
    for client, expected in ((public, main_domain), (local, LOCAL)):
        response = client.get("/__zy/admin/accounts/local-login-bat")
        assert response.status_code == 200
        payload = "".join(line[6:] for line in response.text.splitlines() if line.startswith("::B64:"))
        script = base64.b64decode(payload, validate=True).decode("utf-8-sig")
        assert f"$GatewayUrl = '{expected}'" in script.splitlines()
        assert ' -Method Post -Uri "$GatewayUrl/api/portal/account-sync"' in script
        assert "-Headers @{ 'X-Zy-Sync-Token' = $script:SyncToken }" in script
        assert "/__zy/admin/accounts/sync-by-token" not in script


SYNC = "/api/portal/account-sync"
LEGACY_SYNC = "/__zy/admin/accounts/sync-by-token"


def test_account_sync_rejects_before_reading_body(domain, main_domain):
    token = local_login_script.issue_sync_token(store=domain)["token"]
    invalid = token[:-1] + ("0" if token[-1] != "0" else "1")
    asyncio.run(assert_hidden(main_domain, {}, (SYNC,), protocols=("POST",)))
    asyncio.run(assert_hidden(main_domain, {}, (SYNC,), protocols=("POST",),
                              extra_headers={"X-Zy-Sync-Token": invalid}))
    non_post = ("GET", "HEAD", "PUT", "DELETE", "PATCH", "OPTIONS", "WS")
    asyncio.run(assert_hidden(main_domain, {}, (SYNC,), protocols=non_post,
                              extra_headers={"X-Zy-Sync-Token": token}))
    asyncio.run(assert_hidden(LOCAL, {}, (SYNC,), protocols=non_post,
                              extra_headers={"X-Zy-Sync-Token": token}))


@pytest.mark.parametrize("origin,path", [(PUBLIC, SYNC), (LOCAL, SYNC), (LOCAL, LEGACY_SYNC)])
def test_rejected_sync_header_never_reaches_limiter_or_body(domain, monkeypatch, origin, path):
    limiter = Mock(return_value=(False, 0, 60))
    monkeypatch.setattr(discord_auth.LOGIN_IP_LIMITER, "check_and_hit", limiter)
    verify = Mock(return_value=None)
    monkeypatch.setattr(local_login_script, "consume_sync_token", verify)
    for value in ("invalid", "", "  "):
        asyncio.run(assert_hidden(origin, {}, (path,), protocols=("POST",),
                                  extra_headers={"X-Zy-Sync-Token": value}))
    verify.assert_called_once_with("invalid", burn=False)
    limiter.assert_not_called()


@pytest.mark.parametrize("path", [SYNC, LEGACY_SYNC])
@pytest.mark.parametrize("use_header", [True, False])
def test_loopback_sync_verifies_only_one_source(domain, monkeypatch, path, use_header):
    token = local_login_script.issue_sync_token(store=domain)["token"]
    verify = Mock(wraps=local_login_script.consume_sync_token)
    monkeypatch.setattr(local_login_script, "consume_sync_token", verify)
    monkeypatch.setenv("GATEWAY_UPSTREAM_ADMIN_PASSWORD", "management")
    monkeypatch.setattr(gw, "UPSTREAM_API_KEY", "inference")
    upstream = AsyncMock()
    upstream.post.return_value = httpx.Response(200, json={"imported_count": 1})
    monkeypatch.setattr(gw, "_client", upstream)
    client = TestClient(gw.app, base_url=LOCAL, client=("127.0.0.1", 51001))
    headers = {"X-Zy-Sync-Token": token} if use_header else {}
    body = {"cookies": "test=value", "sync_token": "ignored" if use_header else token}
    response = client.post(path, headers=headers, json=body)
    assert response.status_code == 200
    verify.assert_called_once_with(token, burn=False, **({} if use_header else {"store": domain}))
    upstream.post.assert_awaited_once()
    assert upstream.post.await_args.kwargs["headers"]["Authorization"] == "Bearer management"


def test_account_sync_verifies_once_and_rotates_token(domain, main_domain, monkeypatch):
    token = local_login_script.issue_sync_token(store=domain, name_prefix="Probe")["token"]
    verify = Mock(wraps=local_login_script.consume_sync_token)
    monkeypatch.setattr(local_login_script, "consume_sync_token", verify)
    upstream = AsyncMock()
    upstream.post.return_value = httpx.Response(200, json={"imported_count": 1})
    monkeypatch.setattr(gw, "_client", upstream)
    client = TestClient(gw.app, base_url=main_domain)
    response = client.post(SYNC, headers={"X-Zy-Sync-Token": token}, json={"cookies": "test=value"})
    assert response.status_code == 200
    verify.assert_called_once_with(token, burn=False)
    upstream.post.assert_awaited_once()
    assert upstream.post.await_args.kwargs["json"] == {"cookies": "test=value", "name_prefix": "Probe"}
    rotated = response.json()["next_sync_token"]
    assert rotated != token
    assert local_login_script.consume_sync_token(rotated, store=domain)["name_prefix"] == "Probe"


@pytest.mark.parametrize("env_key,configured_key,alias,expected", [
    (" primary ", "configured", "alias", "primary"),
    ("", "configured", "alias", "configured"),
    ("", "", "alias", "alias"),
    (" ", "", "", "management"),
])
def test_tier_discovery_uses_inference_credentials_only_for_models(
        domain, monkeypatch, env_key, configured_key, alias, expected):
    monkeypatch.setenv("GATEWAY_UPSTREAM_ADMIN_PASSWORD", "management")
    monkeypatch.setenv("GATEWAY_UPSTREAM_API_KEY", env_key)
    monkeypatch.setenv("UPSTREAM_API_KEY", alias)
    monkeypatch.setattr(gw, "UPSTREAM_API_KEY", configured_key)
    seen = {}

    def upstream(request):
        seen[request.url.path] = request.headers.get("authorization")
        if request.url.path == "/v1beta/models":
            return httpx.Response(200, json={"models": [{"name": "models/gemini-4-carbon"}]})
        return httpx.Response(200, json={"accounts": [{"tier": "Pro"}]})

    client = TestClient(gw.app, base_url=LOCAL, client=("127.0.0.1", 51001))
    assert client.post("/__gateway/login", json={"password": "test-password"}).status_code == 200
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(gw, "_client", http)
    try:
        response = client.get("/__zy/admin/tier-reference?refresh=true")
    finally:
        asyncio.run(http.aclose())
    assert response.status_code == 200
    assert seen == {"/rotation/matrix": "Bearer management", "/v1beta/models": "Bearer " + expected}
    assert response.json()["live_model_count"] == 1
    assert response.json()["account_tier_counts"]["Pro"] == 1


def test_security_headers_and_discord_redirects(domain):
    client = TestClient(gw.app, base_url=PUBLIC, follow_redirects=False)
    for url, https, html in ((PUBLIC + "/terms", True, True), (LOCAL + "/terms", False, True),
                             (PUBLIC + "/healthz", True, False)):
        response = client.get(url)
        assert response.status_code == 200
        for key, value in SECURITY_HEADERS.items():
            assert (key, value) in response.headers.raw
        assert response.headers.get("strict-transport-security") == ("max-age=31536000" if https else None)
        assert response.headers.get("cross-origin-opener-policy") == ("same-origin" if html else None)
    invalid = client.get(CALLBACK, params={"state": "invalid"})
    assert invalid.status_code == 302
    assert invalid.headers["cache-control"] == "no-store"
    asyncio.run(assert_hidden(PUBLIC, {}, ("/auth/discord/logout",), protocols=("GET",)))
    assert_redirect(client.post("/auth/discord/logout", headers={"Origin": PUBLIC, "Accept": "text/html"}), "/portal")


@pytest.mark.parametrize("status", [399, 400])
def test_coop_only_for_html_below_400(status):
    async def html(scope, receive, send):
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/html")]})
        await send({"type": "http.response.body", "body": b""})

    response = TestClient(gw.SecurityHeadersMiddleware(html)).get("/")
    assert response.headers.get("cross-origin-opener-policy") == ("same-origin" if status < 400 else None)


def test_client_disconnect_before_response_returns_499():
    async def disconnect(scope, receive, send):
        raise ClientDisconnect()

    response = TestClient(gw.SecurityHeadersMiddleware(disconnect)).get("/")
    assert response.status_code == 499
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", [
    "/__gateway/login", "/__gateway/slug", SYNC, LEGACY_SYNC, "/api/token/", "/v1/my-quota",
    "/__gateway/quota/model-defaults", "/__gateway/quota/default", "/__gateway/quota/model",
    "/__gateway/quota/reset",
])
def test_json_body_disconnect_reaches_gateway_middleware(domain, monkeypatch, path):
    monkeypatch.setattr(gw.token_store, "create", Mock())
    monkeypatch.setattr(gw, "_require_admin_api", lambda request: None)
    monkeypatch.setattr(discord_auth.LOGIN_IP_LIMITER, "check_and_hit", lambda *args: (True, 0, 0))
    scope = dict(type="http", method="POST", path=path, scheme="http", query_string=b"",
                 headers=[(b"host", b"127.0.0.1:3001"), (b"origin", LOCAL.encode()),
                          (b"content-type", b"application/json")], client=("127.0.0.1", 51001))
    receive = AsyncMock(side_effect=[{"type": "http.request", "body": b"{", "more_body": True},
                                     {"type": "http.disconnect"}])
    send = AsyncMock()
    asyncio.run(gw.app(scope, receive, send))
    start, body = [call.args[0] for call in send.await_args_list]
    gw.token_store.create.assert_not_called()
    assert start["status"] == 499
    assert (b"cache-control", b"no-store") in start["headers"]
    assert (b"x-content-type-options", b"nosniff") in start["headers"]
    assert body["body"] == b""


def test_backup_import_guards_before_multipart_and_disconnect_returns_499(domain):
    domain.issue_or_get_discord_key(discord_id=DID, username="admin")
    cookies = state4_cookies(domain)
    headers = [(b"host", b"127.0.0.1:3001"), (b"origin", LOCAL.encode()),
               (b"content-type", b"multipart/form-data; boundary=fixture")]
    auth_headers = [(b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()),
                    (b"x-csrf-token", cookies["gw_csrf"].encode())]

    def upload(extra_headers):
        scope = dict(type="http", method="POST", path="/__zy/admin/backup/import", scheme="http",
                     query_string=b"", headers=headers + extra_headers, client=("127.0.0.1", 51001))
        part = b'--fixture\r\nContent-Disposition: form-data; name="file"; filename="backup.tar.gz"\r\n\r\npartial'
        receive = AsyncMock(side_effect=[{"type": "http.request", "body": part, "more_body": True},
                                         {"type": "http.disconnect"}])
        send = AsyncMock()
        asyncio.run(gw.app(scope, receive, send))
        return send.await_args_list[0].args[0], receive

    denied, receive = upload([])
    assert denied["status"] == 401
    receive.assert_not_awaited()
    start, receive = upload(auth_headers)
    assert receive.await_count == 2
    assert start["status"] == 499
    assert (b"cache-control", b"no-store") in start["headers"]
    domain.set_settings({"admin_totp_secret_enc": "configured"})
    stepup, receive = upload(auth_headers)
    assert stepup["status"] == 428
    receive.assert_not_awaited()


def test_disconnect_during_stream_does_not_buffer_or_restart_response(domain, monkeypatch):
    events = []
    chunk = {"type": "http.response.body", "body": b"data: first\n\n", "more_body": True}

    async def capture(event):
        events.append(event)

    async def stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream")]})
        await send(chunk)
        assert events[-1] == chunk
        raise ClientDisconnect()

    # Exercise FastAPI's exception middleware too, which may try to restart the response.
    proxy = next(route for route in gw.app.routes if getattr(route, "endpoint", None) is gw.proxy)
    monkeypatch.setattr(proxy, "app", stream)
    scope = dict(type="http", method="POST", path="/v1/chat/completions", scheme="http",
                 headers=[(b"host", b"127.0.0.1:3001")], query_string=b"", client=("127.0.0.1", 51001))
    asyncio.run(gw.app(scope, None, capture))
    start, body = events
    assert start["status"] == 200 and body == chunk
