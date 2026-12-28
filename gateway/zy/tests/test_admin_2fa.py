"""Exercise actual gateway routes with isolated stores, real signatures and offline Discord."""
import asyncio
import base64
import hashlib
import json
import re
import time
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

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


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "shared-admin-test-only-secret")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "shared-portal-test-only-secret")
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", HOST)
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
    assert "Max-Age=" + ("2592000" if days else "43200") in header


def assert_error(response, status, code):
    assert response.status_code == status, response.text[:200]
    assert response.json()["code"] == code


def session_claims(client):
    return auth.read_token(gw._admin_secret(), client.cookies["gw_admin"], "session")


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
    now += 601
    assert c.get(path).status_code == 428
    assert post(c, "totp/disable").status_code == 428
    assert post(c, "passkey/register/options").status_code == 428
    assert c.get("/auth/discord/admin-bind").status_code == 428
    assert post(c, "stepup/totp", code=auth.totp_code(secret)).json()["stepup_valid_until"] == int(now)+600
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


def test_session_read_touch_and_idle_lock(store, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    c = browser()
    check_session(login(c, trust_device=True), True)
    lease_id = session_claims(c)["lease_id"]
    initial = store.get_admin_unlock_lease(lease_id)
    assert initial["last_active_at"] == now and initial["expires_at"] == now + 1800
    now += 120
    for _ in range(2):
        state = c.get(API+"session").json()
        assert state["remaining_seconds"] == 1680 and state["lease_expires_at"] == initial["expires_at"]
        assert not state["discord_bound"] and state["portal_url"] == PUBLIC + "/portal"
    assert c.post(API+"touch").status_code == 403
    assert store.get_admin_unlock_lease(lease_id) == initial
    touched = post(c, "touch")
    assert touched.json()["lease_expires_at"] == now + 1800 and "gw_stepup" not in touched.cookies
    renewed = store.get_admin_unlock_lease(lease_id)
    assert renewed["last_active_at"] == now and renewed["expires_at"] == now + 1800
    now += 1799
    assert c.get(API+"session").json()["remaining_seconds"] == 1
    now += 1
    assert_error(post(c, "touch"), 401, "admin_locked")
    assert store.get_admin_unlock_lease(lease_id) == renewed
    for path in (API+"session", "/__zy/admin/overview", "/__gateway/slug"):
        assert_error(c.get(path), 401, "admin_locked")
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


def test_refresh_preserves_only_existing_elevation(store, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    c = browser()
    check_session(login(c))
    expires = now + 600
    now += 90
    refreshed = post(c, "password", new_password="other-password")
    assert "gw_stepup" in refreshed.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == expires
    now = expires + 1
    refreshed = post(c, "revoke-sessions")
    assert refreshed.status_code == 200 and "gw_stepup" not in refreshed.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == 0
    secret = post(c, "totp/setup").json()["secret"]
    verified = post(c, "totp/enable", code=auth.totp_code(secret))
    assert "gw_stepup" in verified.cookies
    assert c.get(API+"config").json()["stepup_valid_until"] == now + 600


def test_revoke_sessions_clears_active_stepup(store):
    c = browser()
    check_session(login(c))
    secret = post(c, "totp/setup").json()["secret"]
    check_session(post(c, "totp/enable", code=auth.totp_code(secret)))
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
    assert portal.post(PORTAL+"unlock/totp", json={}).status_code == 403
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
    assert portal.post(PORTAL+"unlock/totp", json={}).status_code == 403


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
    body = {"code": auth.totp_code(secret), "target_tab": "accounts"}
    assert portal.post(PORTAL+"unlock/totp", json=body, headers={"Origin": BASE}).status_code == 403
    unlocked = portal.post(PORTAL+"unlock/totp", json=body)
    assert unlocked.status_code == 200 and unlocked.json()["unlock_expires_at"] == now + 1800
    assert unlocked.json()["bridge_url"].startswith(BASE + API + "bridge-redeem?ticket=")
    assert portal.post(PORTAL+"unlock/totp", json=body).status_code == 401
    assert portal.get("/api/portal/me").json()["admin_terminal"]["unlocked"]
    now += 1800
    assert_error(portal.post(PORTAL+"bridge"), 401, "admin_locked")
    assert not portal.get("/api/portal/me").json()["admin_terminal"]["unlocked"]
    assert "zy_portal_admin_lease" not in portal.cookies


def test_portal_passkey_bridge_reuses_lease_and_locks_both_hosts(store, portal, monkeypatch):
    c, key = browser(), Authenticator()
    check_session(login(c))
    check_session(key.use(c, "passkey/register"))
    seed_legacy_key(store)
    options = PORTAL+"unlock/passkey/options"
    assert portal.post(options, json={"rp_scope": "admin_host"}).status_code == 400
    challenge = portal.post(options, json={}).json()
    opts = challenge["publicKey"]
    assert opts["rpId"] == PARENT and not challenge["has_legacy_fallback"]
    assert [k["id"] for k in opts["allowCredentials"]] == [auth.b64(key.id)]
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    verify = PORTAL+"unlock/passkey/verify"
    unlocked = portal.post(verify, json={"challenge_ticket": challenge["challenge_ticket"],
                                         "credential": key.credential(opts, origin=PUBLIC)})
    assert unlocked.json()["unlocked"] and "bridge_url" not in unlocked.json()
    lease_cookie, = [h for h in unlocked.headers.get_list("set-cookie") if h.startswith("zy_portal_admin_lease=")]
    assert "HttpOnly" in lease_cookie and "Secure" in lease_cookie and "Domain=" not in lease_cookie
    claims = auth.read_token(gw._admin_secret(), portal.cookies["zy_portal_admin_lease"], "portal_lease")
    assert claims["did"] == DID and claims["browser_bind_hash"] == auth.token_hash(portal.cookies["zy_browser_id"])
    now += 100
    assert portal.get("/api/portal/me").json()["admin_terminal"]["unlock_expires_at"] == now + 1700
    bridge = portal.post(PORTAL+"bridge", json={"target_tab": "admin-security"}).json()
    assert bridge["expires_in"] == 30 and bridge["unlock_expires_at"] == now + 1800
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
    assert post(c, "password", new_password="new-test-password").status_code == 200
    assert b.get_setting("admin_password_hash") == a.get_setting("admin_password_hash")
    secret = post(c, "totp/setup").json()["secret"]
    switch(b)
    assert auth.verify_password("new-test-password", b.get_setting("admin_password_hash"))
    assert post(c, "totp/enable", code=auth.totp_code(secret)).status_code == 200
    switch(a)
    assert token_crypto.decrypt_secret(a.get_setting("admin_totp_secret_enc"), aad=auth.TOTP_AAD) == secret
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
