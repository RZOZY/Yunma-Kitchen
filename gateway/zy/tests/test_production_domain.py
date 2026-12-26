"""Production-domain settings, local forwarding and public entry policy."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import db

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
    monkeypatch.setattr(gw, "_ADMIN_SESSIONS", {})
    store = db.ZyStore(tmp_path / "egg_relay.db")
    store.set_settings({
        "discord_client_id": "test-client", "discord_client_secret": "test-secret",
        "discord_redirect_uri": PUBLIC + CALLBACK, "public_base_url": PUBLIC,
    })
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)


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
    assert len(cookies) == 2 and all("secure" in cookie.lower() for cookie in cookies)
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
    import secrets
    import time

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
