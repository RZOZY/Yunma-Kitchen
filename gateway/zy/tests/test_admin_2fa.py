"""Exercise actual gateway routes with isolated stores, real signatures and offline Discord."""
import asyncio
import base64
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from gateway import gateway as gw
from gateway.zy import admin_auth as auth, backup_mgr, db, discord_auth, peer_sync, token_crypto

HOST = "admin.charity.example.org"
BASE = "https://" + HOST
PARENT = "charity.example.org"
PUBLIC = "https://" + PARENT
API = "/__zy/admin/auth/"
PORTAL = "/api/portal/admin/"
PASSWORD = "first-login-test"
DID = "123456789012345678"
WEEK = 7 * 86400
MONTH = 30 * 86400


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "shared-admin-test-only-secret")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "shared-portal-test-only-secret")
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", HOST)
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", True)
    monkeypatch.setattr(gw, "PUBLIC_REQUIRE_PORTAL", True)
    monkeypatch.setattr(gw, "_LOGIN_FAILS", {})
    monkeypatch.delenv("GATEWAY_PEER_URL", raising=False)
    monkeypatch.delenv("GATEWAY_DEFAULT_PRIMARY", raising=False)
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    monkeypatch.setattr(gw, "_client", None)
    store = db.ZyStore(tmp_path / "gateway/egg_relay.db")
    store.set_settings({"public_base_url": PUBLIC})
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    return store


def browser(base=BASE):
    return TestClient(gw.app, base_url=base, follow_redirects=False, client=("127.0.0.1", 42000))


def login(client, **body):
    return client.post("/__gateway/login", json={"password": PASSWORD, **body})


def post(client, route, **data):
    return client.post(API + route, json=data, headers={"x-csrf-token": client.cookies.get("gw_csrf", "")})


def check_session(response, days=False):
    assert response.status_code in (200, 302)
    for cookie in response.cookies.jar:
        if cookie.name in ("gw_admin", "gw_csrf", "gw_stepup"):
            assert not cookie.domain_specified and cookie.secure
    header = next(h for h in response.headers.get_list("set-cookie") if h.startswith("gw_admin="))
    assert "Domain=" not in header and "HttpOnly" in header and "Secure" in header
    assert "Max-Age=" + ("2592000" if days else "604800") in header


def assert_error(response, status, code):
    assert response.status_code == status, response.text[:200]
    assert response.json()["code"] == code


def session_claims(client):
    return auth.read_token(gw._admin_secret(), client.cookies["gw_admin"], "session")


def stepup_next_totp(client, secret, monkeypatch):
    now = int(time.time()) + 30
    monkeypatch.setattr(time, "time", lambda: now)
    response = post(client, "stepup/totp", code=auth.totp_code(secret))
    assert response.json()["stepup_valid_until"] == now + 1800


def test_host_entry_and_password(store):
    main = browser(PUBLIC)
    for path in ("/login", "/admin", "/admin/zy", "/upstream/", API+"config", API+"public-options",
                 API+"bridge-redeem", "/auth/discord/admin-login", "/auth/discord/admin-callback", "/__zy/admin/overview"):
        assert main.get(path).status_code == 404, path
    assert login(main, portal=gw._admin_portal_token()).status_code == 404
    assert browser("http://localhost:3001").get("/login").status_code == 200
    c = browser()
    assert c.get("/").headers["location"] == "/login"
    check_session(login(c))
    assert c.get("/").headers["location"] == "/admin"
    assert c.post(API+"totp/setup", json={}).status_code == 403
    assert c.post("/__zy/admin/settings", json={"admin_password_hash": "bad"},
                  headers={"x-csrf-token": c.cookies["gw_csrf"]}).status_code == 400
    old = browser()
    check_session(login(old, trust_device=True), True)
    c.cookies.delete("gw_stepup")
    assert post(c, "password", new_password="short").status_code == 400
    assert post(c, "password", new_password="other-password").status_code == 401
    assert post(c, "password", current_password=PASSWORD, new_password="other-password").status_code == 200
    assert store.get_setting("admin_password_hash").startswith("pbkdf2_sha256$600000$")
    assert "admin_password_hash" not in c.get("/__zy/admin/settings").json()
    assert c.get(API+"config").json()["has_custom_password"]
    assert old.get(API+"config").status_code == 401
    assert login(old).status_code == 401
    assert login(old, password="other-password").status_code == 200
    assert post(c, "revoke-sessions").json()["trusted_sessions_ver"] == 3
    assert old.get(API+"config").status_code == 401


def decode_setup(svg):
    # Independently read v9-L format, reserved zones, zigzag and two data blocks.
    assert svg.startswith('<svg viewBox="0 0 61 61"')
    dark = {(int(x)-4, int(y)-4) for x, y in re.findall(r"M(\d+),(\d+)h1", svg)}
    fmt = [(8, i) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(i, 8) for i in (7, 5, 4, 3, 2, 1, 0)]
    assert sum(1 << i for i, xy in enumerate(fmt) if xy in dark) == 0x77c4
    bits = ""
    for i, right in enumerate(list(range(52, 6, -2)) + [5, 3, 1]):
        for y in (range(53) if i % 2 else reversed(range(53))):
            for x in (right, right-1):
                if (x == 6 or y == 6 or (x <= 8 and y <= 8) or (x <= 8 and y >= 45)
                        or (y <= 8 and x >= 45) or (x <= 5 and y >= 42) or (y <= 5 and x >= 42)):
                    continue
                if any(abs(x-a) <= 2 and abs(y-b) <= 2 for a, b in
                       ((6, 26), (26, 6), (26, 26), (26, 46), (46, 26), (46, 46))):
                    continue
                bits += str(int(((x, y) in dark) ^ ((x+y) % 2 == 0)))
    assert len(bits) == 292*8
    stream = bytes(int(bits[i:i+8], 2) for i in range(0, len(bits), 8))
    for j in (0, 1):
        # The generator has roots alpha^0..alpha^29. Check all parity syndromes.
        for exponent in range(30):
            acc = 0
            for word in stream[j::2]:
                for _ in range(exponent):
                    acc = (acc << 1) ^ (0x11d if acc >= 128 else 0)
                acc ^= word
            assert acc == 0
    payload = (stream[:232:2] + stream[1:232:2]).hex()
    assert payload[0] == "4"
    return bytes.fromhex(payload[3:3+2*int(payload[1:3], 16)]).decode()


def test_totp_login_replay_stepup(store, monkeypatch):
    assert auth.totp_code("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59) == "287082"
    c = browser()
    login(c)
    setup = post(c, "totp/setup").json()
    assert decode_setup(setup["qr_svg"]) == setup["otpauth_uri"]
    assert "雲猫小锅饭:Admin" in unquote(setup["otpauth_uri"])
    assert parse_qs(urlsplit(setup["otpauth_uri"]).query)["issuer"] == ["雲猫小锅饭"]
    secret = setup["secret"]
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    assert post(c, "totp/enable", code=auth.totp_code(secret)).status_code == 200
    assert secret not in store.get_setting("admin_totp_secret_enc")
    assert store.get_setting("admin_totp_pending_enc") == ""
    c = browser()
    r = login(c, trust_device=True)
    assert r.json() == {"success": True, "requires_2fa": True, "methods": ["totp"]}
    assert "gw_admin" not in c.cookies and "gw_pre2fa" in c.cookies
    assert post(c, "2fa/totp", code=auth.totp_code(secret)).status_code == 401
    now += 30
    check_session(post(c, "2fa/totp", code=auth.totp_code(secret)), True)
    assert "gw_pre2fa" not in c.cookies
    other = browser()
    login(other)
    assert post(other, "2fa/totp", code=auth.totp_code(secret)).status_code == 401
    monkeypatch.setattr(backup_mgr, "export_migration_tar_bytes", lambda store: b"backup")
    path = "/__zy/admin/backup/export"
    assert c.get(path).content == b"backup"
    now += 1801
    assert c.get(path).status_code == 428
    assert post(c, "totp/disable").status_code == 428
    assert post(c, "passkey/register/options").status_code == 428
    assert c.get("/auth/discord/admin-bind").status_code == 428
    assert post(c, "stepup/totp", code=auth.totp_code(secret)).json()["stepup_valid_until"] == int(now)+1800
    assert c.get(path).content == b"backup"
    assert_error(post(c, "totp/disable"), 409, "last_2fa_protected")
    assert c.get(API+"config").json()["totp_enabled"]
    assert Authenticator().use(c, "passkey/register").status_code == 200
    assert post(c, "totp/disable").status_code == 200
    assert not store.get_setting("admin_totp_secret_enc") and store.is_admin_2fa_active()


def cbor(x):
    def head(major, n):
        if n < 24:
            return bytes([major*32+n])
        size = 1 if n < 256 else 2
        return bytes([major*32+23+size]) + n.to_bytes(size, "big")
    if isinstance(x, int):
        return head(0, x) if x >= 0 else head(1, -x-1)
    if isinstance(x, dict):
        return head(5, len(x)) + b"".join(cbor(k)+cbor(v) for k, v in x.items())
    return head(2, len(x)) + x if isinstance(x, bytes) else head(3, len(x)) + x.encode()


class Authenticator:
    def __init__(self, alg=-7, cred_id=b"test-credential"):
        self.id = cred_id
        self.key = ec.generate_private_key(ec.SECP256R1()) if alg == -7 else rsa.generate_private_key(65537, 2048)
        self.alg = alg

    def credential(self, opts, *, origin=BASE, count=0, rp=PARENT, up=True, uv=True):
        create = "rp" in opts
        raw = json.dumps(dict(type="webauthn.create" if create else "webauthn.get",
                              origin=origin, challenge=opts["challenge"])).encode()
        flags = int(up) | (64 if create else 0) | (4 if uv else 0)
        data = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
        response = {"clientDataJSON": auth.b64(raw)}
        if create:
            key = self.key.public_key().public_numbers()
            if self.alg == -7:
                cose = {1: 2, 3: -7, -1: 1, -2: key.x.to_bytes(32, "big"), -3: key.y.to_bytes(32, "big")}
            else:
                cose = {1: 3, 3: -257, -1: key.n.to_bytes(256, "big"), -2: key.e.to_bytes(3, "big")}
            data += bytes(16) + len(self.id).to_bytes(2, "big") + self.id + cbor(cose)
            response["attestationObject"] = auth.b64(cbor({"fmt": "none", "attStmt": {}, "authData": data}))
        else:
            algorithm = (ec.ECDSA(hashes.SHA256()),) if self.alg == -7 else (padding.PKCS1v15(), hashes.SHA256())
            sig = self.key.sign(data + hashlib.sha256(raw).digest(), *algorithm)
            response.update(authenticatorData=auth.b64(data), signature=auth.b64(sig))
        return dict(id=auth.b64(self.id), rawId=auth.b64(self.id), type="public-key", response=response)

    def use(self, c, op="passkey/login", **kw):
        opts = post(c, op+"/options", name="Test key").json()["publicKey"]
        return post(c, op+"/verify", credential=self.credential(opts, **kw))


@pytest.mark.parametrize("attachment", ["platform", "cross-platform"])
def test_attachment_selection_and_transports(store, attachment):
    c = browser()
    login(c)
    key = Authenticator()
    route = "passkey/register/"
    opts = post(c, route+"options", attachment=attachment).json()["publicKey"]
    assert opts["rp"]["name"] == "雲猫小锅饭 Admin"
    assert opts["user"]["displayName"] == "雲猫管理员"
    selection = opts["authenticatorSelection"]
    assert opts["rp"]["id"] == PARENT
    assert selection["authenticatorAttachment"] == attachment
    platform = attachment == "platform"
    if platform:
        assert selection["residentKey"] == "discouraged"
        assert selection["requireResidentKey"] is False
    else:
        assert selection["residentKey"] == "preferred"
    assert selection["userVerification"] == ("required" if platform else "preferred")
    invalid = {"uv": False} if platform else {"up": False}
    assert post(c, route+"verify", credential=key.credential(opts, **invalid)).status_code == 401
    opts = post(c, route+"options", attachment=attachment).json()["publicKey"]
    assert opts["authenticatorSelection"] == selection
    credential = key.credential(opts, uv=platform)
    hardware = ["usb", "nfc", "ble", "smart-card"]
    credential["response"]["transports"] = ["hybrid", "internal", *hardware, "unknown"]
    assert post(c, route+"verify", credential=credential).status_code == 200
    row, = store.list_admin_passkeys()
    assert row["rp_id"] == PARENT and row["attachment"] == attachment
    assert row["transports"] == (["internal"] if platform else hardware)
    login_opts = post(c, "passkey/login/options").json()["publicKey"]
    assert login_opts["userVerification"] == selection["userVerification"]
    assert login_opts["allowCredentials"][0]["transports"] == row["transports"]
    assert key.use(c, **invalid).status_code == 401
    check_session(key.use(c, uv=platform))


def test_mixed_passkeys_still_require_uv_for_platform(store):
    c = browser()
    check_session(login(c))
    platform = Authenticator()
    check_session(platform.use(c, "passkey/register"))
    assert "gw_stepup" not in c.cookies
    assert post(c, "passkey/register/options").status_code == 428
    assert platform.use(c, "stepup/passkey").status_code == 200
    hardware = Authenticator(cred_id=b"hardware-key")
    opts = post(c, "passkey/register/options", attachment="cross-platform").json()["publicKey"]
    credential = hardware.credential(opts, uv=False)
    credential["response"]["transports"] = ["usb", "hybrid"]
    check_session(post(c, "passkey/register/verify", credential=credential))
    options = post(c, "passkey/login/options").json()["publicKey"]
    assert options["userVerification"] == "preferred"
    assert {k["id"]: k["transports"] for k in options["allowCredentials"]} == {
        auth.b64(platform.id): ["internal"], auth.b64(hardware.id): ["usb"],
    }
    assert post(c, "passkey/login/verify", credential=platform.credential(options, uv=False)).status_code == 401
    check_session(hardware.use(c, uv=False))


def delete_passkey(c, key):
    return c.delete(API+"passkey/"+auth.b64(key.id), headers={"x-csrf-token": c.cookies["gw_csrf"]})


@pytest.mark.parametrize("alg", [-7, -257])
def test_webauthn(store, alg):
    c = browser()
    login(c)
    key = Authenticator(alg)
    assert key.use(c, "passkey/register", rp="other.example").status_code == 401
    assert key.use(c, "passkey/register").json()["passkey"]["alg"] == alg
    assert "public_key_b64" not in c.get(API+"config").text
    c = browser()
    assert key.use(c, origin=PUBLIC).status_code == 401
    assert key.use(c, up=False).status_code == 401
    assert Authenticator(alg).use(c, count=1).status_code == 401
    check_session(key.use(c, count=1))
    assert key.use(browser(), count=1).status_code == 401
    c.cookies.delete("gw_stepup")
    assert post(c, "password", new_password="password-change").status_code == 428
    assert key.use(c, "stepup/passkey", count=2).json()["stepup_valid_until"] > time.time()
    other = browser()
    assert login(other, trust_device=True).json()["requires_2fa"]
    check_session(key.use(other, count=3), True)
    assert "gw_pre2fa" not in other.cookies
    assert store.list_admin_passkeys()[0]["sign_count"] == 3
    assert_error(delete_passkey(c, key), 409, "last_2fa_protected")
    assert store.get_admin_passkey(auth.b64(key.id))["sign_count"] == 3
    assert other.get(API+"config").status_code == 200
    secret = post(c, "totp/setup").json()["secret"]
    assert post(c, "totp/enable", code=auth.totp_code(secret)).status_code == 200
    check_session(key.use(other, count=4))
    assert delete_passkey(c, key).status_code == 200
    assert not store.list_admin_passkeys() and store.is_admin_2fa_active()
    assert other.get(API+"config").status_code == 401


def seed_legacy_key(store):
    key = Authenticator(cred_id=b"legacy")
    public = key.key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    # Pre-migration rows did not record their RP or attachment.
    store.admin_change(int(store.get_setting("admin_sessions_ver")), add_key={
        "id": auth.b64(key.id), "name": "Legacy", "alg": key.alg, "sign_count": 0,
        "public_key_b64": base64.b64encode(public).decode(), "transports_json": "[]",
    })
    return key


def _request_for_host(host):
    return auth.HTTPConnection({
        "type": "http", "scheme": "https", "method": "GET", "path": "/",
        "raw_path": b"/", "query_string": b"", "headers": [(b"host", host.encode())],
        "client": ("127.0.0.1", 42000), "server": (host, 443),
    })


def test_single_main_domain_domains_and_host_only_browser_cookie(store, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "")
    request = _request_for_host(PARENT)
    admin = gw.app.state.admin_auth
    assert admin.domains(request) == (PARENT, "", PUBLIC, "")
    assert admin.usable_rp_ids(request) == [PARENT]
    response = browser(PUBLIC).get("/portal")
    browser_cookie = next(value for value in response.headers.get_list("set-cookie")
                          if value.startswith("zy_browser_id="))
    assert "Domain=" not in browser_cookie


def test_single_main_domain_legacy_passkey_is_not_usable_2fa(store, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "")
    legacy = seed_legacy_key(store)
    request = _request_for_host(PARENT)
    admin = gw.app.state.admin_auth
    assert admin.request_methods(request, store.admin_state()) == []
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret(TOTP_SECRET, aad=auth.TOTP_AAD)})
    assert admin.request_methods(request, store.admin_state()) == ["totp"]
    with pytest.raises(auth.Last2FAProtected):
        store.admin_change(int(store.get_setting("admin_sessions_ver")),
                           {"admin_totp_secret_enc": "", "admin_totp_pending_enc": ""},
                           bump=True, usable_rp_ids=[PARENT])
    store.admin_change(int(store.get_setting("admin_sessions_ver")), remove_key=auth.b64(legacy.id),
                       bump=True, usable_rp_ids=[PARENT])
    assert not store.list_admin_passkeys()


@pytest.mark.parametrize("replacement", ["totp", "passkey"])
def test_ssh_recovers_legacy_only_without_removing_last_factor(store, monkeypatch, replacement):
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "")
    legacy = seed_legacy_key(store)
    origin = "http://127.0.0.1:3001"
    client = browser(origin)
    assert_error(login(client), 409, "no_usable_2fa_for_host")
    assert "gw_admin" not in client.cookies and "gw_stepup" not in client.cookies

    path = db.default_db_path().parent / ".ssh_sso_ticket.json"
    ticket = "single-use-ssh-recovery-ticket"
    path.write_text(json.dumps({"ticket": ticket, "exp": time.time() + 45}), encoding="utf-8")
    url = "/__zy/admin/ssh-sso?t=" + ticket
    assert browser(PUBLIC).get(url).status_code == 404
    assert client.get(url).headers["location"] == "/admin"
    exp = client.get(API + "config").json()["stepup_valid_until"]
    assert time.time() < exp <= time.time() + 1800
    assert "gw_stepup" not in browser(origin).get(url).cookies
    assert_error(delete_passkey(client, legacy), 409, "last_2fa_protected")
    if replacement == "totp":
        secret = post(client, "totp/setup").json()["secret"]
        assert post(client, "totp/enable", code=auth.totp_code(secret)).status_code == 200
        assert_error(post(client, "totp/disable"), 409, "last_2fa_protected")
    else:
        key = Authenticator()
        assert key.use(client, "passkey/register", origin=origin, rp="127.0.0.1").status_code == 200
        assert_error(delete_passkey(client, key), 409, "last_2fa_protected")
    assert delete_passkey(client, legacy).status_code == 200
    assert login(browser(origin)).json()["requires_2fa"]


def test_standalone_admin_requires_exact_https_origin(store, monkeypatch):
    monkeypatch.setattr(gw.edge_check, "public_base_url", lambda: "")
    admin = gw.app.state.admin_auth
    request = _request_for_host(HOST)
    assert admin.domains(request) == (HOST, HOST, "", BASE)
    assert admin.domains(_request_for_host(PARENT)) == ("", "", "", "")
    insecure = _request_for_host(HOST)
    insecure.scope["scheme"] = "http"
    assert admin.domains(insecure) == ("", "", "", "")
    monkeypatch.setattr(gw.edge_check, "public_base_url", lambda: "http://" + PARENT)
    assert admin.domains(_request_for_host(HOST)) == ("", "", "", "")


def test_loopback_passkey_only_login(store, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "")
    origin = "http://127.0.0.1:3001"
    client = browser(origin)
    assert login(client).status_code == 200
    key = Authenticator()
    registered = key.use(client, "passkey/register", origin=origin, rp="127.0.0.1")
    assert registered.json()["passkey"]["rp_id"] == "127.0.0.1"

    fresh = browser(origin)
    assert not fresh.get(API + "public-options").json()["has_totp"]
    assert login(fresh).json()["requires_2fa"]
    assert post(fresh, "passkey/login/options", rp_scope="admin_host").status_code == 400
    assert key.use(fresh, origin=origin, rp="127.0.0.1", count=1).status_code == 200
    assert session_claims(fresh)["mfa"] == 1
    assert not gw.app.state.admin_auth.valid_rp(PUBLIC, PUBLIC, "", "wa_login", "parent")


def test_loopback_cannot_bypass_parent_passkey(store):
    admin = browser()
    check_session(login(admin))
    registered = Authenticator().use(admin, "passkey/register")
    assert registered.json()["passkey"]["rp_id"] == PARENT
    assert session_claims(admin)["mfa"] == 1

    local = browser("http://127.0.0.1:3001")
    denied = login(local)
    assert_error(denied, 409, "no_usable_2fa_for_host")
    assert denied.headers["cache-control"] == "no-store"
    assert "gw_admin" not in local.cookies
    options = local.get(API+"public-options").json()
    assert options["two_fa_enabled"] and not options["has_passkey"] and not options["has_totp"]

    # Present a valid browser-bound MFA session without its step-up cookie.
    for name in ("zy_browser_id", "gw_admin", "gw_csrf"):
        local.cookies.set(name, admin.cookies[name], domain="127.0.0.1")
    assert "gw_stepup" not in local.cookies
    assert local.get(API+"config").json()["two_fa_active"]
    denied = post(local, "password", new_password="password-change")
    assert denied.status_code == 428
    assert denied.json()["error"] == "stepup_required"
    assert denied.json()["methods"] == []
    assert post(local, "revoke-sessions").status_code == 200
    assert session_claims(local)["mfa"] == 1


def test_multi_rp_login_backfill_and_independent_tab_tickets(store):
    store.set_settings({"admin_discord_id": DID})
    legacy = seed_legacy_key(store)
    c = browser()
    first = post(c, "passkey/login/options").json()
    assert first["rp_scope"] == "admin_host" and first["publicKey"]["rpId"] == HOST
    assert store.get_admin_passkey(auth.b64(legacy.id))["rp_id"] == ""
    assert post(c, "passkey/login/verify", credential=legacy.credential(first["publicKey"])).status_code == 401
    assert store.get_admin_passkey(auth.b64(legacy.id))["rp_id"] == ""
    check_session(legacy.use(c, rp=HOST, uv=False))
    assert store.get_admin_passkey(auth.b64(legacy.id))["rp_id"] == HOST
    parent = Authenticator()
    assert parent.use(c, "passkey/register").json()["passkey"]["rp_id"] == PARENT
    lease = store.get_admin_unlock_lease(session_claims(c)["lease_id"])
    for route in ("public-options", "config"):
        data = c.get(API+route).json()
        assert data["parent_rp_id"] == PARENT
        assert data["has_parent_passkey"] and data["has_legacy_passkey"] and data["discord_bound"]
        assert data["lease_expires_at"] == lease["expires_at"]
    assert browser().get(API+"public-options").json()["lease_expires_at"] == 0

    c = browser()
    assert post(c, "passkey/login/options").json()["rp_scope"] == "parent"
    tab1 = post(c, "passkey/login/options", rp_scope="parent").json()
    tab2 = post(c, "passkey/login/options", rp_scope="admin_host").json()
    assert tab1["has_legacy_fallback"] and not tab2["has_legacy_fallback"]
    assert c.cookies["gw_wa_chal"] == tab2["challenge_ticket"] != tab1["challenge_ticket"]
    for tab, rp, key in ((tab1, PARENT, parent), (tab2, HOST, legacy)):
        opts = tab["publicKey"]
        assert opts["rpId"] == rp
        assert [k["id"] for k in opts["allowCredentials"]] == [auth.b64(key.id)]
        body = dict(challenge_ticket=tab["challenge_ticket"], credential=key.credential(opts, rp=rp))
        check_session(post(c, "passkey/login/verify", **body))
        assert post(c, "passkey/login/verify", **body).status_code == 401
    # A valid signature over the requested RP cannot move an existing credential to it.
    assert legacy.use(c, rp=PARENT).status_code == 401
    fallback = post(c, "stepup/passkey/options", rp_scope="admin_host").json()
    assert fallback["publicKey"]["rpId"] == HOST
    assertion = legacy.credential(fallback["publicKey"], rp=HOST)
    assert post(c, "stepup/passkey/verify", credential=assertion).status_code == 200


@pytest.mark.parametrize("trust,ttl", [(False, WEEK), (True, MONTH)])
def test_session_read_touch_and_idle_lock(store, monkeypatch, trust, ttl):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    c = browser()
    check_session(login(c, trust_device=trust), trust)
    assert "gw_stepup" not in c.cookies
    lease_id = session_claims(c)["lease_id"]
    initial = store.get_admin_unlock_lease(lease_id)
    assert initial["last_active_at"] == now and initial["expires_at"] == now + ttl
    now += 120
    for _ in range(2):
        state = c.get(API+"session").json()
        assert state["remaining_seconds"] == ttl - 120 and state["lease_expires_at"] == initial["expires_at"]
        assert not state["discord_bound"] and state["portal_url"] == PUBLIC + "/portal"
    assert c.post(API+"touch").status_code == 403
    assert store.get_admin_unlock_lease(lease_id) == initial
    touched = post(c, "touch")
    assert touched.json()["lease_expires_at"] == now + ttl and "gw_stepup" not in touched.cookies
    renewed = store.get_admin_unlock_lease(lease_id)
    assert renewed["last_active_at"] == now and renewed["expires_at"] == now + ttl
    assert renewed["trusted"] == int(trust)
    assert {"gw_admin", "gw_csrf", "zy_browser_id"} <= set(touched.cookies)
    check_session(touched, trust)
    stale_token = c.cookies["gw_admin"]
    now += ttl - 1
    assert c.get(API+"session").json()["remaining_seconds"] == 1
    now += 1
    assert_error(post(c, "touch"), 401, "admin_locked")
    assert store.get_admin_unlock_lease(lease_id) == renewed
    for path in (API+"session", "/__zy/admin/overview", "/__gateway/slug"):
        assert_error(c.get(path), 401, "admin_locked")
    assert c.get("/admin").headers["location"] == "/login"
    c.cookies.set("gw_admin", stale_token, domain=HOST)
    for path in ("/admin", "/admin/zy"):
        response = c.get(path)
        assert response.status_code == 302 and response.headers["location"] == "/login?locked=1"


@pytest.mark.parametrize("reason", ["manual_lock", "portal_logout"])
def test_revoke_only_same_browser_leases(store, reason):
    c, sibling, independent = browser(), browser(), browser()
    response = login(c)
    browser_id = c.cookies["zy_browser_id"]
    header = next(h for h in response.headers.get_list("set-cookie") if h.startswith("zy_browser_id="))
    assert all(s in header for s in ("Domain=." + PARENT, "HttpOnly", "Secure", "Max-Age=2592000"))
    sibling.cookies.set("zy_browser_id", browser_id, domain="." + PARENT)
    check_session(login(sibling))
    check_session(login(independent))
    ids = [session_claims(b)["lease_id"] for b in (c, sibling, independent)]
    assert len(set(ids)) == 3
    if reason == "manual_lock":
        assert post(c, "lock").status_code == 200
        assert "gw_stepup" not in c.cookies
    else:
        url = PUBLIC + "/auth/discord/logout"
        assert c.post(url, headers={"origin": BASE}).status_code == 403
        assert sibling.get(API+"session").status_code == 200
        assert c.post(url, headers={"origin": PUBLIC, "accept": "application/json"}).status_code == 200
    for lease_id in ids[:2]:
        lease = store.get_admin_unlock_lease(lease_id)
        assert lease["browser_bind_hash"] == auth.token_hash(browser_id)
        assert lease["revoked_at"] and lease["revoked_reason"] == reason
    assert_error(post(sibling, "touch"), 401, "admin_locked")
    assert not store.get_admin_unlock_lease(ids[2])["revoked_at"]
    assert independent.get(API+"session").status_code == 200


@pytest.mark.parametrize("route", ["totp/enable", "passkey/register"])
def test_elevated_enrollment_preserves_deadline(store, monkeypatch, route):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    c, key = browser(), Authenticator()
    check_session(login(c))
    check_session(key.use(c, "passkey/register"))
    assert "gw_stepup" not in c.cookies and c.get(API+"config").json()["stepup_valid_until"] == 0
    assert cookie_age(key.use(c), "gw_stepup") == 1800
    previous = c.cookies["gw_admin"]
    now += 300
    if route == "totp/enable":
        secret = post(c, "totp/setup").json()["secret"]
        response = post(c, route, code=auth.totp_code(secret))
    else:
        response = Authenticator(cred_id=b"second").use(c, route)
    check_session(response)
    assert previous != c.cookies["gw_admin"] and cookie_age(response, "gw_stepup") == 1500
    assert c.get(API+"config").json()["stepup_valid_until"] == now + 1500


def test_refresh_preserves_only_existing_elevation(store, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    c = browser()
    check_session(login(c))
    assert "gw_stepup" not in c.cookies
    secret = post(c, "totp/setup").json()["secret"]
    check_session(post(c, "totp/enable", code=auth.totp_code(secret)))
    assert "gw_stepup" not in c.cookies
    assert post(c, "password", new_password="other-password").status_code == 428
    now += 30
    assert post(c, "stepup/totp", code=auth.totp_code(secret)).status_code == 200
    expires = now + 1800
    now += 90
    refreshed = post(c, "password", new_password="other-password")
    assert "gw_stepup" in refreshed.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == expires
    now = expires + 1
    refreshed = post(c, "revoke-sessions")
    assert refreshed.status_code == 200 and "gw_stepup" not in refreshed.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == 0
    verified = post(c, "stepup/totp", code=auth.totp_code(secret))
    assert "gw_stepup" in verified.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == now + 1800


def test_revoke_sessions_clears_active_stepup(store, monkeypatch):
    c = browser()
    check_session(login(c))
    secret = post(c, "totp/setup").json()["secret"]
    check_session(post(c, "totp/enable", code=auth.totp_code(secret)))
    stepup_next_totp(c, secret, monkeypatch)
    config = c.get(API+"config").json()
    assert config["totp_enabled"] and config["stepup_valid_until"] > time.time()
    assert "gw_stepup" in c.cookies

    revoked = post(c, "revoke-sessions")
    check_session(revoked)
    deletion, = [h for h in revoked.headers.get_list("set-cookie") if h.startswith("gw_stepup=")]
    assert all(attr in deletion for attr in ("Max-Age=0", "Path=/", "Secure", "HttpOnly"))
    assert "gw_stepup" not in c.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == 0
    for route in ("totp/disable", "passkey/register/options"):
        response = post(c, route)
        assert response.status_code == 428
        assert response.json()["error"] == "stepup_required"


@pytest.fixture
def portal(store, monkeypatch):
    store.set_settings({"admin_discord_id": DID})
    monkeypatch.setattr(store, "has_complete_upstream_caps", lambda: True)
    user, _ = store.issue_or_get_discord_key(discord_id=DID, username="admin")
    c = browser(PUBLIC)
    c.cookies.set("zy_portal_session", discord_auth.issue_portal_session(DID, session_ver=user["session_ver"]),
                  domain=PARENT)
    c.headers["Origin"] = PUBLIC
    return c


def test_portal_terminal_eligibility_and_setup(store, portal):
    store.set_settings({"admin_discord_id": ""})
    member = portal.get("/api/portal/me").json()
    assert not member["user"]["is_admin"] and "admin_terminal" not in member
    assert portal.post(PORTAL+"unlock/totp", json={}).status_code == 404
    store.set_settings({"admin_discord_id": DID})
    terminal = portal.get("/api/portal/me").json()["admin_terminal"]
    assert terminal["eligible"] and not terminal["unlocked"] and terminal["unlock_expires_at"] == 0
    assert not terminal["two_fa_configured"] and not terminal["methods"]
    assert terminal["admin_login_url"] == BASE + "/login"
    assert_error(portal.post(PORTAL+"bridge"), 401, "admin_locked")
    for path in ("unlock/totp", "unlock/passkey/options", "unlock/passkey/verify"):
        response = portal.post(PORTAL+path, json={})
        assert_error(response, 403, "two_fa_setup_required")
        assert response.json()["admin_login_url"] == BASE + "/login"
    store.update_discord_user(DID, {"is_banned": True})
    banned = portal.get("/api/portal/me").json()
    assert banned["user"]["is_banned"] and "admin_terminal" not in banned
    assert portal.post(PORTAL+"unlock/totp", json={}).status_code == 404


ADMIN_COOKIES = {"gw_admin", "gw_csrf", "gw_stepup", auth.PORTAL_LEASE}
TOTP_SECRET = "A"*32


def assert_public_lease(store, portal, response, source, target=None, *, trusted=False):
    check_session(response, trusted)
    if target:
        result = response.json()
        assert result["same_origin_admin"] is True and result["unlocked"] is True
        assert result["admin_url"] == result["bridge_url"] == "/admin/zy?tab=" + target
        assert "gw_stepup" in response.cookies
    assert ADMIN_COOKIES - {"gw_stepup"} <= set(response.cookies)
    for cookie in response.cookies.jar:
        if cookie.name in ADMIN_COOKIES:
            assert cookie.secure and not cookie.domain_specified and cookie.path == "/"
    assert portal.cookies["gw_csrf"] == gw._csrf_token_for(portal.cookies["gw_admin"])
    claims = auth.read_token(gw._admin_secret(), response.cookies[auth.PORTAL_LEASE], "portal_lease")
    session = session_claims(portal)
    assert session["mfa"] == 1 and session["lease_id"] == claims["lease_id"]
    lease = store.get_admin_unlock_lease(session["lease_id"])
    assert lease["source"] == source and not lease["revoked_at"]
    assert lease["admin_ver"] == claims["admin_ver"] == session["ver"]
    assert lease["write_epoch"] == claims["write_epoch"] == session["write_epoch"]
    assert lease["discord_id"] == claims["did"] == DID
    assert lease["portal_session_ver"] == claims["sv"] == int(store.get_discord_user(DID)["session_ver"])
    assert lease["browser_bind_hash"] == claims["browser_bind_hash"] == auth.token_hash(portal.cookies["zy_browser_id"])
    return lease


def assert_public_cleared(portal, response):
    assert not ADMIN_COOKIES.intersection(portal.cookies)
    for name in ADMIN_COOKIES:
        header, = [h for h in response.headers.get_list("set-cookie") if h.startswith(name + "=")]
        assert "Max-Age=0" in header and "Domain=" not in header and "Path=/" in header


def test_portal_legacy_only_requires_admin_host_or_totp(store, portal, monkeypatch):
    seed_legacy_key(store)
    terminal = portal.get("/api/portal/me").json()["admin_terminal"]
    assert terminal["has_legacy_only_passkey"] and terminal["two_fa_configured"]
    assert "passkey" not in terminal["methods"]
    denied = portal.post(PORTAL+"unlock/passkey/options", json={})
    assert_error(denied, 409, "legacy_passkey_admin_host_only")
    assert denied.json()["admin_login_url"] == BASE + "/login"
    secret = "A"*32
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret(secret, aad=auth.TOTP_AAD)})
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    portal.cookies.set("zy_portal_session", discord_auth.issue_portal_session(
        DID, session_ver=int(store.get_discord_user(DID)["session_ver"]), ttl_seconds=WEEK + 3600), domain=PARENT)
    body = {"code": auth.totp_code(secret), "target_tab": "accounts"}
    assert portal.post(PORTAL+"unlock/totp", json=body, headers={"Origin": BASE}).status_code == 403
    unlocked = portal.post(PORTAL+"unlock/totp", json=body)
    assert unlocked.status_code == 200 and unlocked.json()["unlock_expires_at"] == now + WEEK
    lease = assert_public_lease(store, portal, unlocked, "portal_totp", "accounts")
    assert store.peer.admin_snapshot()["admin_unlock_leases"] == [lease]
    assert portal.get(unlocked.json()["admin_url"]).status_code == 200
    assert portal.post(PORTAL+"unlock/totp", json=body).status_code == 401
    assert portal.get("/api/portal/me").json()["admin_terminal"]["unlocked"]
    now += WEEK
    assert_error(portal.post(PORTAL+"bridge"), 401, "admin_locked")
    assert not portal.get("/api/portal/me").json()["admin_terminal"]["unlocked"]
    assert not ADMIN_COOKIES.intersection(portal.cookies)
    assert portal.get(API+"session").status_code == 404


@pytest.mark.parametrize("trusted", [False, True])
def test_portal_passkey_bridge_reuses_lease_and_locks_both_hosts(store, portal, monkeypatch, trusted):
    ttl = MONTH if trusted else WEEK
    c, key = browser(), Authenticator()
    check_session(login(c))
    check_session(key.use(c, "passkey/register"))
    seed_legacy_key(store)
    options = PORTAL+"unlock/passkey/options"
    assert portal.post(options, json={"rp_scope": "admin_host"}).status_code == 400
    challenge = portal.post(options, json={}).json()
    opts = challenge["publicKey"]
    assert challenge["rp_scope"] == "parent"
    assert auth.read_token(gw._admin_secret(), challenge["challenge_ticket"], "wa_portal")["rp_id"] == PARENT
    assert opts["rpId"] == PARENT and not challenge["has_legacy_fallback"]
    assert [k["id"] for k in opts["allowCredentials"]] == [auth.b64(key.id)]
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    verify = PORTAL+"unlock/passkey/verify"
    before = {row["lease_id"] for row in store.peer.admin_snapshot()["admin_unlock_leases"]}
    unlocked = portal.post(verify, json={"target_tab": "accounts", "challenge_ticket": challenge["challenge_ticket"],
                                         "trust_device": trusted, "credential": key.credential(opts, origin=PUBLIC)})
    lease = assert_public_lease(store, portal, unlocked, "portal_passkey", "accounts", trusted=trusted)
    assert lease["trusted"] == int(trusted) and cookie_age(unlocked, "gw_stepup") == 1800
    assert {row["lease_id"] for row in store.peer.admin_snapshot()["admin_unlock_leases"]} - before == {lease["lease_id"]}
    lease_cookie, = [h for h in unlocked.headers.get_list("set-cookie") if h.startswith("zy_portal_admin_lease=")]
    assert "HttpOnly" in lease_cookie and "Secure" in lease_cookie and "Domain=" not in lease_cookie
    claims = auth.read_token(gw._admin_secret(), portal.cookies["zy_portal_admin_lease"], "portal_lease")
    assert claims["did"] == DID and claims["browser_bind_hash"] == auth.token_hash(portal.cookies["zy_browser_id"])
    now += 100
    assert portal.get("/api/portal/me").json()["admin_terminal"]["unlock_expires_at"] == now + ttl - 100
    bridge_response = portal.post(PORTAL+"bridge", json={"target_tab": "admin-security"})
    renewed = assert_public_lease(store, portal, bridge_response, "portal_passkey", "admin-security", trusted=trusted)
    assert renewed["lease_id"] == lease["lease_id"] and renewed["expires_at"] == now + ttl
    assert {row["lease_id"] for row in store.peer.admin_snapshot()["admin_unlock_leases"]} == before | {lease["lease_id"]}
    assert portal.get(API+"config").json()["stepup_valid_until"] == now + 1700
    now += 1700
    assert "gw_stepup" not in portal.post(PORTAL+"bridge").cookies
    assert post(portal, "totp/setup").status_code == 428
    locked = portal.post(PORTAL+"lock")
    assert locked.status_code == 200
    assert_public_cleared(portal, locked)
    assert portal.get(API+"session").status_code == 404
    assert store.get_admin_unlock_lease(lease["lease_id"])["revoked_at"]
    assert "zy_portal_session" in portal.cookies
    assert_error(portal.post(PORTAL+"bridge"), 401, "admin_locked")


def test_6a_rollback_uses_single_use_cross_host_bridge(store, portal, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", False)
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret(TOTP_SECRET, aad=auth.TOTP_AAD)})
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    unlocked = portal.post(PORTAL+"unlock/totp", json={"code": auth.totp_code(TOTP_SECRET), "target_tab": "accounts"})
    assert unlocked.json()["bridge_url"].startswith(BASE + API + "bridge-redeem?ticket=")
    assert not unlocked.json().get("same_origin_admin") and "admin_url" not in unlocked.json()
    claims = auth.read_token(gw._admin_secret(), portal.cookies[auth.PORTAL_LEASE], "portal_lease")
    now += 100
    bridge = portal.post(PORTAL+"bridge", json={"target_tab": "admin-security"}).json()
    assert not {"gw_admin", "gw_csrf", "gw_stepup"}.intersection(portal.cookies)
    assert portal.get("/admin/zy").status_code == 404
    assert bridge["expires_in"] == 30 and bridge["unlock_expires_at"] == now + WEEK
    url = bridge["bridge_url"]
    assert url.startswith(BASE + API + "bridge-redeem?ticket=")
    proof = discord_auth.verify_portal_bridge_ticket(parse_qs(urlsplit(url).query)["ticket"][0], "portal_to_admin")
    assert proof["lease_id"] == claims["lease_id"] and proof["exp"] == now + 30
    admin = browser()
    assert admin.get(url).status_code == 403
    admin.cookies.set("zy_browser_id", portal.cookies["zy_browser_id"], domain="." + PARENT)
    assert admin.get(url, headers={"Sec-Purpose": "prefetch"}).status_code == 204
    before = store.peer.admin_snapshot()["admin_unlock_leases"]
    redeemed = admin.get(url)
    check_session(redeemed)
    assert redeemed.status_code == 302 and redeemed.headers["location"] == "/admin/zy?tab=admin-security"
    assert redeemed.headers["referrer-policy"] == "no-referrer"
    assert session_claims(admin)["lease_id"] == claims["lease_id"]
    assert store.peer.admin_snapshot()["admin_unlock_leases"] == before
    assert "gw_stepup" not in admin.cookies and "gw_csrf" in admin.cookies
    assert admin.get(url).status_code == 403
    assert post(admin, "totp/setup").status_code == 428
    assert portal.post(PORTAL+"lock").status_code == 200
    assert "zy_portal_admin_lease" not in portal.cookies and "zy_portal_session" in portal.cookies
    assert_error(admin.get(API+"session"), 401, "admin_locked")
    assert_error(portal.post(PORTAL+"bridge"), 401, "admin_locked")


@pytest.mark.parametrize("base", [BASE, "http://127.0.0.1:3001"])
def test_discord(store, monkeypatch, base):
    store.set_settings({"discord_client_id": "id", "discord_client_secret": "secret"})
    identity = dict(id=DID, username="yunma")

    def discord(request):
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "test-token"})
        assert request.url.path.endswith("/users/@me")
        return httpx.Response(200, json=identity)
    client = httpx.AsyncClient(transport=httpx.MockTransport(discord))
    monkeypatch.setattr(gw, "_client", client)

    def callback(c, mode="login"):
        r = c.get("/auth/discord/admin-"+mode+"?trust_device=1")
        query = parse_qs(urlsplit(r.headers["location"]).query)
        assert query["scope"] == ["identify"]
        redirect = query["redirect_uri"][0]
        assert redirect == base + ("/auth/discord/admin-callback" if base == BASE else "/auth/discord/callback")
        return redirect + "?code=mock&state=" + query["state"][0]
    c = browser(base)
    login(c)
    assert "discord_bound=1" in c.get(callback(c, "bind")).headers["location"]
    assert store.get_setting("admin_discord_id") == DID
    assert store.get_setting("admin_discord_username") == "yunma"
    if base != BASE:
        seed_legacy_key(store)
        c = browser(base)
        denied = c.get(callback(c))
        assert "当前访问域名无可用的二步验证凭据" in unquote(denied.headers["location"])
        assert "gw_admin" not in c.cookies and "gw_pre2fa" not in c.cookies
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret("A"*32, aad=auth.TOTP_AAD)})
    c = browser(base)
    url = callback(c)
    assert "error=" in c.get(url.replace("code=mock", "code=")).headers["location"]
    assert "error=" in c.get(url+"&error=access_denied").headers["location"]
    assert "error=" in browser(base).get(url).headers["location"]
    assert c.get(url).headers["location"] == "/login?pre_2fa=1"
    assert "gw_pre2fa" in c.cookies and "gw_admin" not in c.cookies
    assert "error=" in c.get(url).headers["location"]
    identity["id"] = "123456789012345679"
    c = browser(base)
    assert "非授权管理员" in unquote(c.get(callback(c)).headers["location"])
    assert "gw_admin" not in c.cookies and "gw_pre2fa" not in c.cookies
    asyncio.run(client.aclose())


@pytest.fixture
def peers(store, tmp_path):
    nodes = []
    for node, role in (("node-sg", "primary"), ("node-hk", "secondary")):
        cfg = peer_sync.PeerConfig(node, role, "https://peer.example.org", "test-shared-peer-secret")
        nodes.append(db.ZyStore(tmp_path/node/"gateway/egg_relay.db", peer_config=cfg, data_dir=tmp_path/node))
    a, b = nodes
    for local, remote in ((a, b), (b, a)):
        app = FastAPI()
        peer_sync.register_peer_routes(app, lambda r=remote: r)
        local.peer.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=local.peer.config.url)
        local.set_settings({"public_base_url": PUBLIC})
    yield a, b
    for node in nodes:
        asyncio.run(node.peer.client.aclose())


def test_loopback_rejects_password_only_session_on_both_nodes(peers, monkeypatch):
    primary, secondary = peers
    monkeypatch.setattr(db, "_GLOBAL_STORE", primary)
    local = browser("http://127.0.0.1:3001")
    assert login(local).status_code == 200
    claims = session_claims(local)
    assert claims["mfa"] == 0
    assert asyncio.run(secondary.peer.pull(quick=True))
    monkeypatch.setattr(db, "_GLOBAL_STORE", secondary)
    assert local.get(API+"session").status_code == 200

    # Keep the lease version valid so rejection depends on the primary's MFA state.
    seed_legacy_key(primary)
    assert int(primary.get_setting("admin_sessions_ver")) == claims["ver"]
    for node in (secondary, primary):
        monkeypatch.setattr(db, "_GLOBAL_STORE", node)
        assert session_claims(local) == claims
        assert_error(local.get(API+"session"), 401, "admin_locked")


def test_cold_secondary_never_self_authorizes(peers, monkeypatch):
    primary, secondary = peers
    assert primary.peer.is_auth_primary()
    assert not secondary.peer.explicit_auth_primary() and not secondary.peer.last_peer_node_id
    assert not secondary.peer.is_auth_primary()
    monkeypatch.setattr(db, "_GLOBAL_STORE", secondary)
    c = browser()
    assert_error(login(c), 503, "cluster_auth_unavailable")
    assert_error(c.get(API+"public-options"), 503, "cluster_auth_unavailable")
    assert "gw_admin" not in c.cookies and not secondary.peer.admin_snapshot()["admin_unlock_leases"]


async def unreachable(*args, **kwargs):
    raise httpx.ConnectError("test network partition")


@pytest.mark.parametrize("partitioned", [False, True])
def test_secondary_rechecks_revoked_session_with_primary(peers, monkeypatch, partitioned):
    primary, secondary = peers
    monkeypatch.setattr(db, "_GLOBAL_STORE", primary)
    c = browser()
    check_session(login(c))
    lease_id = session_claims(c)["lease_id"]
    assert asyncio.run(secondary.peer.pull(quick=True))
    monkeypatch.setattr(db, "_GLOBAL_STORE", secondary)
    assert c.get(API+"session").status_code == 200
    stale = secondary.peer.admin_snapshot()
    assert primary.revoke_admin_unlock_leases(lease_id=lease_id) == 1
    assert not secondary.get_admin_unlock_lease(lease_id)["revoked_at"]
    if partitioned:
        monkeypatch.setattr(secondary.peer, "_post_peer", unreachable)
        assert_error(c.get(API+"session"), 503, "cluster_auth_unavailable")
        assert_error(post(c, "touch"), 503, "cluster_auth_unavailable")
    else:
        assert_error(c.get(API+"session"), 401, "admin_locked")
        secondary.peer.merge(stale)
        assert secondary.get_admin_unlock_lease(lease_id)["revoked_at"]


@pytest.mark.parametrize("emergency", [False, True])
def test_promote_transfers_only_fenced_active_leases(peers, monkeypatch, emergency):
    primary, secondary = peers
    old_epoch = primary.peer.current_write_epoch
    live = primary.create_admin_unlock_lease(1, browser_bind_hash="current")
    revoked = primary.create_admin_unlock_lease(1, browser_bind_hash="revoked")
    secondary.peer.merge(primary.peer.admin_snapshot())
    primary.revoke_admin_unlock_leases(lease_id=revoked["lease_id"])
    if emergency:
        monkeypatch.setattr(secondary.peer, "_post_peer", unreachable)
        with pytest.raises(ValueError, match="隔离"):
            asyncio.run(secondary.peer.promote())
        assert not secondary.peer.is_auth_primary() and secondary.peer.current_write_epoch == old_epoch
    asyncio.run(secondary.peer.promote(emergency=emergency))
    new_epoch = secondary.peer.current_write_epoch
    assert secondary.peer.is_auth_primary() and new_epoch > old_epoch
    assert not secondary.verify_admin_unlock_lease(live["lease_id"], 1, old_epoch)
    assert not secondary.verify_admin_unlock_lease(revoked["lease_id"], 1, new_epoch)
    transferred = secondary.verify_admin_unlock_lease(live["lease_id"], 1, new_epoch)
    if emergency:
        assert transferred is None
    else:
        assert primary.peer.is_fenced and not primary.peer.is_auth_primary()
        assert primary.peer.current_write_epoch == new_epoch
        assert transferred["expires_at"] == live["expires_at"]
        assert secondary.get_admin_unlock_lease(revoked["lease_id"])["revoked_at"]
    assert secondary.create_admin_unlock_lease(1)["write_epoch"] == new_epoch


def test_peer_passkey_metadata_survives_legacy_snapshot(peers, monkeypatch):
    primary, secondary = peers
    monkeypatch.setattr(db, "_GLOBAL_STORE", primary)
    c = browser()
    check_session(login(c))
    check_session(Authenticator().use(c, "passkey/register"))
    snapshot = primary.peer.admin_snapshot()
    secondary.peer.merge(snapshot)
    key, = snapshot["admin_passkeys"]
    key.update(rp_id="", attachment="", updated_at=key["updated_at"] + 60)
    secondary.peer.merge(snapshot)
    row = secondary.get_admin_passkey(key["id"])
    assert row["rp_id"] == PARENT and row["attachment"] == "platform"
    key["rp_id"] = HOST
    with pytest.raises(ValueError, match="RP"):
        secondary.peer.merge(snapshot)
    assert secondary.get_admin_passkey(key["id"])["rp_id"] == PARENT


def test_peer_replication_and_cross_node_challenge(peers, monkeypatch):
    a, b = peers

    def switch(node):
        assert asyncio.run(node.peer.pull()), node.peer.status()
        monkeypatch.setattr(db, "_GLOBAL_STORE", node)
    switch(a)
    c = browser()
    login(c)
    assert post(c, "password", new_password="new-test-password", current_password=PASSWORD).status_code == 200
    assert b.get_setting("admin_password_hash") == a.get_setting("admin_password_hash")
    secret = post(c, "totp/setup").json()["secret"]
    switch(b)
    assert auth.verify_password("new-test-password", b.get_setting("admin_password_hash"))
    assert post(c, "totp/enable", code=auth.totp_code(secret)).status_code == 200
    switch(a)
    assert token_crypto.decrypt_secret(a.get_setting("admin_totp_secret_enc"), aad=auth.TOTP_AAD) == secret
    stepup_next_totp(c, secret, monkeypatch)
    key = Authenticator()
    assert key.use(c, "passkey/register").status_code == 200
    switch(b)
    assert a.list_admin_passkeys() == b.list_admin_passkeys()
    c = browser()
    opts = post(c, "passkey/login/options").json()["publicKey"]
    switch(a)
    ticket = c.cookies["gw_wa_chal"]
    credential = key.credential(opts)
    assert post(c, "passkey/login/verify", credential=credential).status_code == 200
    switch(b)
    replay = browser()
    replay.cookies.set("gw_wa_chal", ticket)
    assert post(replay, "passkey/login/verify", credential=credential).status_code == 401
    old = c.cookies["gw_admin"]
    browser_id = c.cookies["zy_browser_id"]
    assert post(c, "revoke-sessions").status_code == 200
    assert a.get_setting("admin_sessions_ver") == b.get_setting("admin_sessions_ver")
    switch(a)
    assert a.get_setting("admin_sessions_ver") == b.get_setting("admin_sessions_ver")
    stale_browser = browser()
    stale_browser.cookies.set("zy_browser_id", browser_id, domain="." + PARENT)
    stale_browser.cookies.set("gw_admin", old, domain=HOST)
    assert_error(stale_browser.get(API+"config"), 401, "admin_locked")
    assert key.use(c, "stepup/passkey").status_code == 200
    stale = a.peer.snapshot()
    assert delete_passkey(c, key).status_code == 200
    switch(b)
    b.peer.merge(stale)
    assert not b.list_admin_passkeys()
    assert b.is_admin_2fa_active()


OTHER_DID = "123456789012345679"


def unlock_public(store, portal, monkeypatch):
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret(TOTP_SECRET, aad=auth.TOTP_AAD)})
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    unlocked = portal.post(PORTAL+"unlock/totp", json={"code": auth.totp_code(TOTP_SECRET), "target_tab": "accounts"})
    lease = assert_public_lease(store, portal, unlocked, "portal_totp", "accounts")
    now += 30  # The next TOTP must be fresh for step-up or a late unlock.
    return lease


@pytest.fixture
def elevated(store, portal, monkeypatch):
    unlock_public(store, portal, monkeypatch)
    response = post(portal, "stepup/totp", code=auth.totp_code(TOTP_SECRET))
    assert response.status_code == 200 and "gw_stepup" in portal.cookies
    return portal


def assert_public_refresh(store, client, response, previous, *, version_change=True):
    assert ADMIN_COOKIES - {"gw_stepup"} <= set(response.cookies)
    lease = assert_public_lease(store, client, response, "portal_refresh")
    assert lease["lease_id"] != previous["lease_id"]
    assert lease["admin_ver"] == int(store.get_setting("admin_sessions_ver"))
    if version_change:
        assert lease["admin_ver"] == previous["ver"] + 1
        assert not store.verify_admin_unlock_lease(previous["lease_id"], previous["ver"], previous["write_epoch"])
    assert client.get(API+"session").status_code == 200


def test_public_security_changes_refresh_lease(store, elevated):
    c = elevated
    previous = session_claims(c)
    changed = post(c, "password", current_password=PASSWORD, new_password="other-password")
    assert_public_refresh(store, c, changed, previous)
    assert auth.verify_password("other-password", store.get_setting("admin_password_hash"))

    key = Authenticator()
    previous = session_claims(c)
    registered = key.use(c, "passkey/register", origin=PUBLIC)
    assert_public_refresh(store, c, registered, previous)
    assert store.get_admin_passkey(auth.b64(key.id))["rp_id"] == PARENT

    previous = session_claims(c)
    assert_public_refresh(store, c, delete_passkey(c, key), previous)
    assert not store.list_admin_passkeys()
    assert "gw_stepup" in c.cookies
    previous = session_claims(c)
    assert_public_refresh(store, c, post(c, "revoke-sessions"), previous)
    assert "gw_stepup" not in c.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == 0


def test_public_change_rolls_back_if_refresh_insert_fails(store, elevated):
    # Fail the lease write after the password update. Both writes must roll back together.
    previous = session_claims(elevated)
    before = store.get_setting("admin_password_hash")
    with store._connect() as conn:
        conn.execute("""
            CREATE TRIGGER fail_refresh BEFORE INSERT ON admin_unlock_leases
            WHEN NEW.source = 'portal_refresh'
            BEGIN SELECT RAISE(ABORT, 'test lease insert failure'); END
        """)
    c = TestClient(gw.app, base_url=PUBLIC, cookies=elevated.cookies, raise_server_exceptions=False,
                   headers={"Origin": PUBLIC}, follow_redirects=False)
    response = post(c, "password", current_password=PASSWORD, new_password="other-password")
    assert response.status_code >= 400
    assert store.get_setting("admin_password_hash") == before
    assert int(store.get_setting("admin_sessions_ver")) == previous["ver"]
    assert elevated.get(API+"session").status_code == 200
    with store._connect() as conn:
        conn.execute("DROP TRIGGER fail_refresh")
    retry = post(c, "password", current_password=PASSWORD, new_password="other-password")
    assert_public_refresh(store, c, retry, previous)


def test_public_passkey_stepup_elevates_without_rotating_lease(store, elevated):
    key = Authenticator()
    assert key.use(elevated, "passkey/register", origin=PUBLIC).status_code == 200
    elevated.cookies.delete("gw_stepup")
    previous = session_claims(elevated)
    stepped = key.use(elevated, "stepup/passkey", origin=PUBLIC, count=1)
    assert stepped.status_code == 200 and stepped.json()["stepup_valid_until"] > time.time()
    assert "gw_stepup" in elevated.cookies and store.get_admin_passkey(auth.b64(key.id))["sign_count"] == 1
    assert session_claims(elevated) == previous
    assert_public_refresh(store, elevated, delete_passkey(elevated, key), previous)


@pytest.mark.parametrize("new_id", [OTHER_DID, ""], ids=["rebind", "unlink"])
def test_public_discord_change_locks_admin(store, elevated, new_id):
    response = post(elevated, "discord", admin_discord_id=new_id)
    assert response.status_code == 200
    assert response.json() == {"success": True, "admin_locked": True, "redirect_url": "/portal"}
    assert store.get_setting("admin_discord_id") == new_id
    assert_public_cleared(elevated, response)
    assert elevated.get(API+"session").status_code == 404


@pytest.mark.parametrize("base", [PUBLIC, "http://127.0.0.1:3001", BASE])
def test_session_and_config_portal_origin(store, portal, monkeypatch, base):
    if base == PUBLIC:
        unlock_public(store, portal, monkeypatch)
        c = portal
    else:
        c = browser(base)
        assert login(c).status_code == 200
    for path in ("session", "config"):
        response = c.get(API+path)
        assert response.status_code == 200
        data = response.json()
        assert data["same_origin_portal"] is (base != BASE)
        assert data["portal_url"] == (PUBLIC + "/portal" if base == BASE else "/portal")


def test_public_webauthn_parent_only(store, portal, monkeypatch):
    seed_legacy_key(store)
    unlock_public(store, portal, monkeypatch)
    assert post(portal, "stepup/totp", code=auth.totp_code(TOTP_SECRET)).status_code == 200
    assert post(portal, "passkey/login/options").status_code == 404
    for route in ("passkey/register", "stepup/passkey"):
        assert post(portal, route+"/options", rp_scope="admin_host").status_code == 400
        options = post(portal, route+"/options", rp_scope="parent")
        assert options.status_code == 200
        data = options.json()
        assert data["rp_scope"] == "parent" and data["has_legacy_fallback"] is False
        opts = data["publicKey"]
        if route == "passkey/register":
            assert opts["rp"]["id"] == PARENT
            key = Authenticator()
            registered = post(portal, route+"/verify", credential=key.credential(opts, origin=PUBLIC))
            assert registered.status_code == 200
        else:
            assert opts["rpId"] == PARENT
            assert [item["id"] for item in opts["allowCredentials"]] == [auth.b64(key.id)]


def test_public_callback_rejects_admin_login(store, elevated):
    store.set_settings({"discord_client_id": "id", "discord_client_secret": "secret"})
    assert elevated.get("/auth/discord/admin-login").status_code == 404
    # Carry a genuine admin_login state from loopback into an unlocked public session.
    local = browser("http://127.0.0.1:3001")
    local.cookies.set("zy_browser_id", elevated.cookies["zy_browser_id"], domain="127.0.0.1")
    start = local.get("/auth/discord/admin-login")
    assert start.status_code == 302
    query = parse_qs(urlsplit(start.headers["location"]).query)
    for name, value in start.cookies.items():
        if name != "zy_browser_id":
            elevated.cookies.set(name, value, domain=PARENT)
    response = elevated.get("/auth/discord/callback", params={"code": "mock", "state": query["state"][0]})
    assert response.status_code == 404


@pytest.mark.parametrize("bound_id", [DID, OTHER_DID], ids=["same", "different"])
def test_public_discord_admin_bind(store, elevated, monkeypatch, bound_id):
    store.set_settings({"discord_client_id": "id", "discord_client_secret": "secret"})
    callback = PUBLIC + "/auth/discord/callback"

    def discord(request):
        if request.url.path.endswith("/oauth2/token"):
            assert parse_qs(request.content.decode())["redirect_uri"] == [callback]
            return httpx.Response(200, json={"access_token": "test-token"})
        assert request.url.path.endswith("/users/@me")
        return httpx.Response(200, json={"id": bound_id, "username": "yunma"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(discord))
    monkeypatch.setattr(gw, "_client", client)
    try:
        previous = session_claims(elevated)
        start = elevated.get("/auth/discord/admin-bind")
        assert start.status_code == 302
        query = parse_qs(urlsplit(start.headers["location"]).query)
        assert query["redirect_uri"] == [callback]
        response = elevated.get(callback, params={"code": "mock", "state": query["state"][0]})
        assert response.status_code == 302
        assert store.get_setting("admin_discord_id") == bound_id
        if bound_id == DID:
            assert response.headers["location"] == "/admin/zy?tab=admin-security&discord_bound=1"
            assert_public_refresh(store, elevated, response, previous, version_change=False)
        else:
            assert response.headers["location"] == "/portal"
            assert_public_cleared(elevated, response)
            assert elevated.get(API+"session").status_code == 404
    finally:
        asyncio.run(client.aclose())


def test_public_logout_fences_late_unlock(store, elevated, monkeypatch):
    portal = elevated
    lease = store.get_admin_unlock_lease(session_claims(portal)["lease_id"])
    now = int(time.time()) + 30
    monkeypatch.setattr(time, "time", lambda: now)
    late = browser(PUBLIC)
    late.headers["Origin"] = PUBLIC
    late.cookies.update(portal.cookies)
    token_hash = auth.token_hash(portal.cookies["zy_portal_session"])
    for _ in range(2):
        response = portal.post("/auth/discord/logout", headers={"accept": "application/json"})
        assert response.status_code == 200
        assert "zy_portal_session" not in portal.cookies
        assert_public_cleared(portal, response)
    assert store.get_admin_unlock_lease(lease["lease_id"])["revoked_reason"] == "portal_logout"
    nonces = store.peer.admin_snapshot()["admin_auth_nonces"]
    assert any(row["nonce"] == "logout_fence:" + token_hash and row["expires_at"] > now for row in nonces)
    assert store.create_portal_admin_lease(
        admin_ver=lease["admin_ver"], did=DID, sv=lease["portal_session_ver"],
        browser_bind_hash=lease["browser_bind_hash"], source="portal_totp", portal_tok_hash=token_hash,
    ) is None
    denied = late.post(PORTAL+"unlock/totp", json={"code": auth.totp_code(TOTP_SECRET)})
    assert_error(denied, 401, "admin_locked")


@contextmanager
def paused_rpc(store, monkeypatch, operation, call, *args, **kwargs):
    rpc = store.peer.admin_auth_rpc
    ready, resume = Event(), Event()

    async def pause_before_write(op, payload):
        if op == operation:
            ready.set()
            assert await asyncio.to_thread(resume.wait, 5)
        return await rpc(op, payload)

    monkeypatch.setattr(store.peer, "admin_auth_rpc", pause_before_write)
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(call, *args, **kwargs)
        try:
            assert ready.wait(5)
            yield
        finally:
            resume.set()
        assert_error(future.result(timeout=5), 401, "admin_locked")


def test_single_revoke_blocks_inflight_standalone_change(store, monkeypatch):
    a, b = browser(), browser()
    check_session(login(a))
    check_session(login(b, trust_device=True), True)
    config = a.get(API+"config").json()
    mine, target = config["devices"]
    with paused_rpc(store, monkeypatch, "admin_change", post, b, "revoke-sessions"):
        revoked = post(a, "devices/revoke", mode="single", device_id=target["device_id"])
        assert revoked.json()["revoked_count"] == 1
    assert int(store.get_setting("admin_sessions_ver")) == config["trusted_sessions_ver"]
    assert a.get(API+"config").json()["devices"] == [mine]
    assert_error(b.get(API+"session"), 401, "admin_locked")


def test_logout_during_public_unlock(store, portal, monkeypatch):
    unlock_public(store, portal, monkeypatch)
    pending = browser(PUBLIC)
    pending.cookies.update(portal.cookies)
    pending.headers["Origin"] = PUBLIC
    with paused_rpc(store, monkeypatch, "create_portal_lease", pending.post, PORTAL+"unlock/totp",
                    json={"code": auth.totp_code(TOTP_SECRET)}):
        assert portal.post("/auth/discord/logout", headers={"accept": "application/json"}).status_code == 200
    assert all(row["revoked_at"] for row in store.peer.admin_snapshot()["admin_unlock_leases"])


@pytest.fixture
def secondary_portal(peers, monkeypatch):
    primary, secondary = peers
    monkeypatch.setattr(db, "_GLOBAL_STORE", primary)
    for node in peers:
        monkeypatch.setattr(node, "has_complete_upstream_caps", lambda: True)
    primary.set_settings({"admin_discord_id": DID})
    user, _ = primary.issue_or_get_discord_key(discord_id=DID, username="admin")
    c = browser(PUBLIC)
    c.headers["Origin"] = PUBLIC
    c.cookies.set("zy_portal_session", discord_auth.issue_portal_session(DID, session_ver=user["session_ver"]),
                  domain=PARENT)
    unlock_public(primary, c, monkeypatch)
    assert asyncio.run(secondary.peer.pull())
    monkeypatch.setattr(db, "_GLOBAL_STORE", secondary)
    assert c.get(API+"session").status_code == 200
    return c


def test_public_primary_outage_recovers_without_cookie_loss(peers, secondary_portal, monkeypatch):
    _, secondary = peers
    c = secondary_portal
    saved = {name: c.cookies[name] for name in (auth.PORTAL_LEASE, "gw_admin")}
    with monkeypatch.context() as partition:
        partition.setattr(secondary.peer, "_post_peer", unreachable)
        for path in ("/admin/zy", API+"session", API+"config", "/auth/discord/admin-bind"):
            response = c.get(path)
            assert response.status_code == 404 and response.json() == {"error": "not found"}
            assert "set-cookie" not in response.headers
        for route in ("bridge", "unlock/totp", "unlock/passkey/options", "unlock/passkey/verify", "lock"):
            response = c.post(PORTAL+route, json={})
            assert response.status_code == 503, route
            assert response.json() == {"ok": False, "code": "cluster_auth_unavailable",
                                       "message": "管理认证主站暂不可用"}
        me = c.get("/api/portal/me")
        assert me.status_code == 200
        terminal = me.json()["admin_terminal"]
        assert terminal["unlocked"] is False and terminal["auth_unavailable"] is True
        assert {name: c.cookies[name] for name in saved} == saved
    assert c.get(API+"session").status_code == 200
    assert c.get("/api/portal/me").json()["admin_terminal"]["unlocked"] is True


@pytest.mark.parametrize("emergency", [False, True])
def test_public_lease_after_promotion(peers, secondary_portal, monkeypatch, emergency):
    primary, secondary = peers
    c = secondary_portal
    claims = session_claims(c)
    if emergency:
        monkeypatch.setattr(secondary.peer, "_post_peer", unreachable)
    asyncio.run(secondary.peer.promote(emergency=emergency))
    assert secondary.peer.current_write_epoch > claims["write_epoch"]
    args = claims["lease_id"], claims["ver"], claims["write_epoch"]
    assert not secondary.verify_admin_unlock_lease(*args)
    if emergency:
        assert not secondary.verify_admin_unlock_lease(*args, allow_promoted=True)
        assert c.get(API+"session").status_code == 404
        assert_error(c.post(PORTAL+"bridge"), 401, "admin_locked")
    else:
        assert primary.peer.is_fenced
        lease = secondary.verify_admin_unlock_lease(*args, allow_promoted=True)
        assert lease["write_epoch"] == secondary.peer.current_write_epoch
        assert c.get(API+"session").status_code == 200
        assert c.post(PORTAL+"bridge").status_code == 200


def cookie_age(response, name):
    header, = [h for h in response.headers.get_list("set-cookie") if h.startswith(name + "=")]
    return int(re.search(r"Max-Age=([0-9]+)", header).group(1))


def unlock_with_trust(store, portal, trust=True):
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret(TOTP_SECRET, aad=auth.TOTP_AAD)})
    portal.headers.update({"user-agent": "Windows NT 10.0 Chrome/130 Safari/537 Edg/130",
                           "x-forwarded-for": "203.0.113.52"})
    result = portal.post(PORTAL+"unlock/totp", json={"code": auth.totp_code(TOTP_SECRET), "trust_device": trust})
    assert result.status_code == 200, result.text
    claims = auth.read_token(gw._admin_secret(), portal.cookies[auth.PORTAL_LEASE], "portal_lease")
    return result, store.get_admin_unlock_lease(claims["lease_id"])


@pytest.fixture
def redeemed_admin(store, portal, monkeypatch):
    monkeypatch.setattr(gw, "GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN", False)
    _, origin = unlock_with_trust(store, portal)
    url = portal.post(PORTAL+"bridge", json={"target_tab": "admin-security"}).json()["bridge_url"]
    assert url.startswith(BASE + API + "bridge-redeem?ticket=")
    admin = browser()
    admin.cookies.set("zy_browser_id", portal.cookies["zy_browser_id"], domain="." + PARENT)
    assert admin.get(url).status_code == 302
    assert session_claims(admin)["lease_id"] == origin["lease_id"]
    return admin, origin


@pytest.mark.parametrize("case", ["banned", "session_ver"])
def test_redeemed_bridge_refresh_preserves_discord_boundary(store, redeemed_admin, case):
    admin, origin = redeemed_admin
    response = post(admin, "revoke-sessions")
    check_session(response, days=True)
    renewed = store.get_admin_unlock_lease(session_claims(admin)["lease_id"])
    assert renewed["lease_id"] != origin["lease_id"]
    assert store.get_admin_unlock_lease(origin["lease_id"])["revoked_at"]
    assert renewed["discord_id"] == origin["discord_id"] == DID
    assert renewed["portal_session_ver"] == origin["portal_session_ver"] == store.get_discord_user(DID)["session_ver"]
    assert renewed["source"] == "portal_refresh" and renewed["trusted"] == 1
    assert renewed["expires_at"] - renewed["created_at"] == MONTH
    for key in ("device_label", "ip_masked", "browser_bind_hash"):
        assert renewed[key] == origin[key]
    assert admin.get(API+"session").status_code == 200
    with db.closing(store._connect()) as conn, conn:
        if case == "banned":
            conn.execute("UPDATE discord_users SET is_banned=1 WHERE discord_id=?", (DID,))
        else:
            conn.execute("UPDATE discord_users SET session_ver=session_ver+1 WHERE discord_id=?", (DID,))
    assert_error(admin.get(API+"session"), 401, "admin_locked")


@pytest.mark.parametrize("new_id", [OTHER_DID, ""], ids=["rebind", "unlink"])
def test_redeemed_bridge_discord_change_locks_admin(store, redeemed_admin, monkeypatch, new_id):
    admin, origin = redeemed_admin
    stepup_next_totp(admin, TOTP_SECRET, monkeypatch)
    response = post(admin, "discord", admin_discord_id=new_id)
    assert response.status_code == 200
    assert response.json() == {"success": True, "admin_locked": True, "redirect_url": "/login?locked=1"}
    assert store.get_setting("admin_discord_id") == new_id
    assert_public_cleared(admin, response)
    only_lease, = store.peer.admin_snapshot()["admin_unlock_leases"]
    assert only_lease["lease_id"] == origin["lease_id"] and only_lease["revoked_at"]


@pytest.mark.parametrize("trust,ttl", [(True, MONTH), (False, WEEK), ("true", WEEK), (1, WEEK)])
def test_dual_touch_slides_only_lease_and_preserves_stepup(store, portal, monkeypatch, trust, ttl):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    portal.get("/portal")
    unlocked, lease = unlock_with_trust(store, portal, trust)
    assert lease["trusted"] == int(trust is True)
    assert lease["device_label"] == "Windows PC · Edge" and lease["ip_masked"] == "203.0.113.*"
    assert unlocked.json()["unlock_expires_at"] == now + ttl
    until = now + 1800

    def check_cookies(response):
        for name in ("gw_admin", "gw_csrf", auth.PORTAL_LEASE):
            assert cookie_age(response, name) == ttl
        assert cookie_age(response, "zy_browser_id") == MONTH
        assert cookie_age(response, "gw_stepup") == until - now
        assert portal.get(API+"config").json()["stepup_valid_until"] == until
        assert session_claims(portal)["trust"] is (trust is True)
        assert session_claims(portal)["exp"] == now + ttl

    check_cookies(unlocked)
    now += 75
    assert portal.post(PORTAL+"touch", headers={"origin": BASE}).status_code == 403
    assert portal.post(API+"touch").status_code == 403
    assert store.get_admin_unlock_lease(lease["lease_id"]) == lease
    portal.headers.update({"user-agent": "Android Chrome/130", "x-forwarded-for": "2001:db8:432:1::8"})
    touched = portal.post(PORTAL+"touch")
    assert touched.json() == {"ok": True, "unlocked": True, "unlock_expires_at": now + ttl}
    check_cookies(touched)
    now += 60
    touched = post(portal, "touch")
    assert touched.json()["lease_expires_at"] == now + ttl
    check_cookies(touched)
    renewed = store.get_admin_unlock_lease(lease["lease_id"])
    assert renewed["last_active_at"] == now and renewed["expires_at"] == now + ttl
    assert renewed["device_label"] == "Android · Chrome" and renewed["ip_masked"] == "2001:db8:432::*"
    now += 60
    bridge = portal.post(PORTAL+"bridge", json={"trust_device": not trust})
    assert "zy_browser_id" not in bridge.cookies
    assert cookie_age(bridge, "gw_stepup") == until - now
    now = until + 1
    for response in (post(portal, "touch"), portal.post(PORTAL+"touch"), portal.post(PORTAL+"bridge")):
        assert response.status_code == 200 and "gw_stepup" not in response.cookies
    assert portal.get(API+"config").json()["stepup_valid_until"] == 0
    portal.cookies.set("gw_admin", "invalid", domain=PARENT)
    touched = portal.post(PORTAL+"touch")
    assert touched.status_code == 200 and set(touched.cookies) == {auth.PORTAL_LEASE, "zy_browser_id"}
    assert portal.post(PORTAL+"lock").status_code == 200
    assert_error(portal.post(PORTAL+"touch"), 401, "admin_locked")


def test_trusted_relogin_reseeds_without_writes_and_logout_ends_trust(store, portal, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    _, lease = unlock_with_trust(store, portal)
    now += WEEK + 321
    for name in ADMIN_COOKIES:
        portal.cookies.delete(name)
    def relogin():
        portal.cookies.set("zy_portal_session", discord_auth.issue_portal_session(DID, session_ver=lease["portal_session_ver"]),
                           domain=PARENT)
    relogin()
    other = browser(PUBLIC)
    other.cookies.set("zy_portal_session", portal.cookies["zy_portal_session"], domain=PARENT)
    assert not other.get("/api/portal/me").json()["admin_terminal"]["unlocked"]
    writes = []
    connect = store._connect
    def traced():
        conn = connect()
        conn.set_trace_callback(lambda sql: writes.append(sql.split()[0]) if
                                sql.lstrip().upper().startswith(("UPDATE", "DELETE", "INSERT", "REPLACE")) else None)
        return conn
    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", traced)
        me = portal.get("/api/portal/me")
        assert me.json()["admin_terminal"]["unlocked"]
        assert set(me.cookies) == {auth.PORTAL_LEASE}
        assert cookie_age(me, auth.PORTAL_LEASE) == lease["expires_at"] - now
        assert auth.read_token(gw._admin_secret(), me.cookies[auth.PORTAL_LEASE], "portal_lease")["exp"] == lease["expires_at"]
        assert "set-cookie" not in portal.get("/api/portal/me").headers
        assert not writes
    assert store.get_admin_unlock_lease(lease["lease_id"]) == lease
    assert set(portal.post(PORTAL+"touch").cookies) == {auth.PORTAL_LEASE, "zy_browser_id"}
    portal.cookies.delete(auth.PORTAL_LEASE)
    assert portal.post("/auth/discord/logout", headers={"accept": "application/json"}).status_code == 200
    assert store.get_admin_unlock_lease(lease["lease_id"])["revoked_reason"] == "portal_logout"
    now += 601
    relogin()
    assert not portal.get("/api/portal/me").json()["admin_terminal"]["unlocked"]


@pytest.mark.parametrize("case", ["untrusted", "expired", "revoked", "epoch", "version", "sv", "banned", "fence"])
def test_trusted_browser_and_devices_respect_invalidation(store, portal, case):
    _, lease = unlock_with_trust(store, portal, case != "untrusted")
    portal.cookies.delete(auth.PORTAL_LEASE)
    binding = lease["browser_bind_hash"]
    mutations = {"expired": "expires_at=1", "revoked": "revoked_at=1",
                 "epoch": "write_epoch=write_epoch-1", "version": "admin_ver=admin_ver-1"}
    with db.closing(store._connect()) as conn, conn:
        if case in mutations:
            conn.execute("UPDATE admin_unlock_leases SET " + mutations[case])
        elif case == "sv":
            conn.execute("UPDATE discord_users SET session_ver=session_ver+1")
            portal.cookies.set("zy_portal_session", discord_auth.issue_portal_session(
                DID, session_ver=lease["portal_session_ver"] + 1), domain=PARENT)
        elif case == "banned":
            conn.execute("UPDATE discord_users SET is_banned=1,ban_expires_at=?", (time.time()+86400,))
        elif case == "fence":
            store.revoke_admin_unlock_leases(portal_tok_hash=auth.token_hash(portal.cookies["zy_portal_session"]))
    me = portal.get("/api/portal/me")
    assert not me.json().get("admin_terminal", {}).get("unlocked")
    assert auth.PORTAL_LEASE not in me.cookies
    assert bool(store.list_active_admin_devices(binding)) == (case in ("untrusted", "fence"))


def test_portal_refresh_preserves_trusted_metadata(store, portal):
    _, lease = unlock_with_trust(store, portal)
    portal.headers["user-agent"] = "Firefox/128"
    stale_cookie = portal.cookies[auth.PORTAL_LEASE]
    result = post(portal, "password", new_password="new-admin-password")
    check_session(result, True)
    renewed = store.get_admin_unlock_lease(session_claims(portal)["lease_id"])
    assert renewed["source"] == "portal_refresh" and renewed["trusted"] == 1
    assert renewed["expires_at"] - renewed["created_at"] == MONTH
    for key in ("device_label", "ip_masked", "browser_bind_hash", "portal_session_ver"):
        assert renewed[key] == lease[key]
    assert store.get_admin_unlock_lease(lease["lease_id"])["revoked_at"]
    portal.cookies.set(auth.PORTAL_LEASE, stale_cookie, domain=PARENT)
    restored = portal.get("/api/portal/me")
    assert restored.json()["admin_terminal"]["unlocked"]
    claims = auth.read_token(gw._admin_secret(), restored.cookies[auth.PORTAL_LEASE], "portal_lease")
    assert claims["lease_id"] == renewed["lease_id"]


def test_grouped_device_revoke_exact_target_and_others(store, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    current, other, last = browser(), browser(), browser()
    check_session(login(current))
    now += 5
    check_session(login(other, trust_device=True), True)
    now += 5
    check_session(login(other))
    now += 5
    check_session(login(last))
    cfg = current.get(API+"config").json()
    mine, recent, grouped = cfg["devices"]
    assert mine["is_current"] and not recent["is_current"] and not grouped["is_current"]
    assert grouped["trusted"] and grouped["created_at"] == now-10 and grouped["last_active_at"] == now-5
    assert grouped["expires_at"] == now-10+MONTH and grouped["device_label"] == "已授权设备"
    assert set(grouped) == {"device_id", "device_label", "ip_masked", "is_current", "trusted", "source",
                            "created_at", "last_active_at", "expires_at"}
    binding = auth.token_hash(other.cookies["zy_browser_id"])
    assert grouped["device_id"] == hashlib.sha256(("admin_dev:"+binding).encode()).hexdigest()[:16]
    path = "devices/revoke"
    assert current.post(API+path, json={"mode": "all"}).status_code == 403
    assert current.post(API+path, json={"mode": "all"}, headers={
        "origin": PUBLIC, "x-csrf-token": current.cookies["gw_csrf"]}).status_code == 403
    for payload in ({}, {"mode": "single"}, {"mode": "single", "device_id": "x"*16}, {"mode": "other"}):
        assert post(current, path, **payload).status_code == 400
    assert post(current, path, mode="single", device_id="0"*16).json()["revoked_count"] == 0
    response = post(current, path, mode="single", device_id=grouped["device_id"])
    assert "set-cookie" not in response.headers
    assert response.json() == {"success": True, "ok": True, "revoked_count": 2, "devices": [mine, recent]}
    assert_error(other.get(API+"session"), 401, "admin_locked")
    assert last.get(API+"session").status_code == 200
    result = post(current, path, mode="others")
    assert result.json() == {"success": True, "ok": True, "revoked_count": 1, "devices": [mine]}
    assert_error(last.get(API+"session"), 401, "admin_locked")
    assert current.get(API+"config").json()["trusted_sessions_ver"] == cfg["trusted_sessions_ver"]
    result = post(current, path, mode="single", device_id=mine["device_id"])
    assert result.json() == {"ok": True, "success": True, "admin_locked": True, "redirect_url": "/login?locked=1"}
    assert_public_cleared(current, result)
    assert int(store.get_setting("admin_sessions_ver")) == cfg["trusted_sessions_ver"]


def test_revoke_all_public_has_no_successor(store, portal):
    _, lease = unlock_with_trust(store, portal)
    store.create_admin_unlock_lease(lease["admin_ver"], browser_bind_hash="other")
    result = post(portal, "devices/revoke", mode="all")
    assert result.json() == {"ok": True, "success": True, "admin_locked": True, "redirect_url": "/portal"}
    assert_public_cleared(portal, result)
    assert "zy_portal_session" in portal.cookies
    assert not portal.get("/api/portal/me").json()["admin_terminal"]["unlocked"]
    assert int(store.get_setting("admin_sessions_ver")) == lease["admin_ver"] + 1
    rows = store.peer.admin_snapshot()["admin_unlock_leases"]
    assert len(rows) == 2 and all(r["revoked_at"] for r in rows)


def test_standby_trusted_restore_uses_primary_without_snapshot_writes(peers, secondary_portal, monkeypatch):
    primary, secondary = peers
    client = secondary_portal
    binding = auth.token_hash(client.cookies["zy_browser_id"])
    session = session_claims(client)
    old = primary.get_admin_unlock_lease(session["lease_id"])
    trusted = primary.create_portal_admin_lease(
        admin_ver=session["ver"], did=DID, sv=old["portal_session_ver"], browser_bind_hash=binding,
        portal_tok_hash=auth.token_hash(client.cookies["zy_portal_session"]), source="portal_totp", trusted=1)
    assert secondary.get_admin_unlock_lease(trusted["lease_id"]) is None
    client.cookies.delete(auth.PORTAL_LEASE)
    monkeypatch.setattr(secondary.peer, "merge", lambda *_: pytest.fail("GET must not merge a snapshot"))
    response = client.get("/api/portal/me")
    assert response.json()["admin_terminal"]["unlocked"]
    assert auth.read_token(gw._admin_secret(), response.cookies[auth.PORTAL_LEASE],
                           "portal_lease")["lease_id"] == trusted["lease_id"]
    assert primary.get_admin_unlock_lease(trusted["lease_id"]) == trusted
    primary.revoke_admin_unlock_leases(browser_bind_hash=binding)
    assert not client.get("/api/portal/me").json()["admin_terminal"]["unlocked"]


def test_standalone_mfa_touch_rebinds_without_extending_elevation(store, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    store.set_settings({"admin_totp_secret_enc": token_crypto.encrypt_secret(TOTP_SECRET, aad=auth.TOTP_AAD)})
    client = browser()
    assert login(client, trust_device=True).json()["requires_2fa"]
    result = post(client, "2fa/totp", code=auth.totp_code(TOTP_SECRET))
    assert cookie_age(result, "gw_stepup") == 1800
    first = client.cookies["gw_admin"]
    lease_id = session_claims(client)["lease_id"]
    now += 300
    client.headers["user-agent"] = "Linux Firefox/134"
    renewed = post(client, "touch")
    assert cookie_age(renewed, "gw_stepup") == 1500
    assert cookie_age(renewed, "gw_csrf") == MONTH
    assert first != client.cookies["gw_admin"] and session_claims(client)["lease_id"] == lease_id
    assert client.get(API+"config").json()["stepup_valid_until"] == now+1500
    assert store.get_admin_unlock_lease(lease_id)["device_label"] == "Linux · Firefox"
    now += 1501
    assert "gw_stepup" not in post(client, "touch").cookies
    assert post(client, "totp/setup").status_code == 428


def test_logout_without_browser_cookie_uses_signed_lease_binding(store, portal):
    _, lease = unlock_with_trust(store, portal)
    sibling = store.create_admin_unlock_lease(lease["admin_ver"], browser_bind_hash=lease["browser_bind_hash"])
    other = store.create_admin_unlock_lease(lease["admin_ver"], browser_bind_hash="independent")
    portal.cookies.delete("zy_browser_id")
    assert portal.post("/auth/discord/logout", headers={"accept": "application/json"}).status_code == 200
    for row in (lease, sibling):
        assert store.get_admin_unlock_lease(row["lease_id"])["revoked_reason"] == "portal_logout"
    assert not store.get_admin_unlock_lease(other["lease_id"])["revoked_at"]
