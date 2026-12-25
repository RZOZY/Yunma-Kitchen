"""Exercise actual gateway routes with isolated stores, real signatures and offline Discord."""
import asyncio
import hashlib
import json
import re
import time
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import admin_auth as auth, backup_mgr, db, peer_sync, token_crypto

HOST = "admin.charity.example.org"
BASE = "https://" + HOST
API = "/__zy/admin/auth/"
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
    store = db.ZyStore(tmp_path / "gateway/egg_relay.db")
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    return store


def browser(base=BASE):
    return TestClient(gw.app, base_url=base, follow_redirects=False, client=("127.0.0.1", 42000))


def login(client, **body):
    return client.post("/__gateway/login", json={"password": PASSWORD, **body})


def post(client, route, **data):
    return client.post(API + route, json=data, headers={"x-csrf-token": client.cookies.get("gw_csrf", "")})


def check_session(response, days=False):
    header = next(h for h in response.headers.get_list("set-cookie") if h.startswith("gw_admin="))
    assert "Domain=" not in header and "HttpOnly" in header and "Secure" in header
    assert "Max-Age=" + ("2592000" if days else "43200") in header


def test_host_entry_and_password(store):
    main = browser("https://charity.example.org")
    for path in ("/login", "/admin", "/admin/zy", "/upstream/", API+"config", API+"public-options",
                 "/auth/discord/admin-login", "/auth/discord/admin-callback", "/__zy/admin/overview"):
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
    assert post(c, "totp/disable").status_code == 200
    assert not store.is_admin_2fa_active()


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
    def __init__(self, alg=-7):
        self.id = b"test-credential"
        self.key = ec.generate_private_key(ec.SECP256R1()) if alg == -7 else rsa.generate_private_key(65537, 2048)
        self.alg = alg

    def credential(self, opts, *, origin=BASE, count=0, rp=HOST, up=True, uv=True):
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


@pytest.mark.parametrize("attachment", ["platform", "platform_compat", "cross-platform", "any"])
def test_attachment_selection_and_transports(store, attachment):
    c = browser()
    login(c)
    key = Authenticator()
    route = "passkey/register/"
    opts = post(c, route+"options", attachment=attachment).json()["publicKey"]
    assert opts["rp"]["name"] == "雲猫小锅饭 Admin"
    assert opts["user"]["displayName"] == "雲猫管理员"
    selection = opts["authenticatorSelection"]
    assert selection.get("authenticatorAttachment") == (None if attachment in ("any", "platform_compat") else attachment)
    if attachment in ("platform", "platform_compat"):
        assert selection["residentKey"] == "discouraged"
        assert selection["requireResidentKey"] is False
    else:
        assert selection["residentKey"] == "preferred"
    assert selection["userVerification"] == ("required" if attachment == "platform" else "preferred")
    if attachment == "platform":
        assert post(c, route+"verify", credential=key.credential(opts, uv=False)).status_code == 401
        opts = post(c, route+"options").json()["publicKey"]
        assert opts["authenticatorSelection"] == selection
    credential = key.credential(opts, uv=attachment == "platform")
    credential["response"]["transports"] = []
    assert post(c, route+"verify", credential=credential).status_code == 200
    creds = post(c, "passkey/login/options").json()["publicKey"]["allowCredentials"]
    expected = {"platform": ["internal"], "platform_compat": ["internal", "hybrid"]}
    assert creds[0]["transports"] == expected.get(attachment, [])


@pytest.mark.parametrize("alg", [-7, -257])
def test_webauthn(store, alg):
    c = browser()
    login(c)
    key = Authenticator(alg)
    assert key.use(c, "passkey/register", rp="other.example").status_code == 401
    assert key.use(c, "passkey/register").json()["passkey"]["alg"] == alg
    assert "public_key_b64" not in c.get(API+"config").text
    c = browser()
    assert key.use(c, origin="https://charity.example.org").status_code == 401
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
    assert c.delete(API+"passkey/"+auth.b64(key.id), headers={"x-csrf-token": c.cookies["gw_csrf"]}).status_code == 200
    assert not store.is_admin_2fa_active()
    assert other.get(API+"config").status_code == 401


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


def test_peer_replication_and_cross_node_challenge(store, tmp_path, monkeypatch):
    nodes = []
    for node, role in (("node-sg", "primary"), ("node-hk", "secondary")):
        cfg = peer_sync.PeerConfig(node, role, "https://peer.example.org", "test-shared-peer-secret")
        nodes.append(db.ZyStore(tmp_path/node/"gateway/egg_relay.db", peer_config=cfg, data_dir=tmp_path/node))
    a, b = nodes
    for local, remote in ((a, b), (b, a)):
        app = FastAPI()
        peer_sync.register_peer_routes(app, lambda r=remote: r)
        local.peer.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=local.peer.config.url)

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
    assert post(c, "revoke-sessions").status_code == 200
    assert a.get_setting("admin_sessions_ver") == b.get_setting("admin_sessions_ver")
    switch(a)
    assert a.get_setting("admin_sessions_ver") == b.get_setting("admin_sessions_ver")
    assert browser().get(API+"config", headers={"Cookie": "gw_admin="+old}).status_code == 401
    assert key.use(c, "stepup/passkey").status_code == 200
    stale = a.peer.snapshot()
    assert c.delete(API+"passkey/"+auth.b64(key.id), headers={"X-CSRF-Token": c.cookies["gw_csrf"]}).status_code == 200
    switch(b)
    b.peer.merge(stale)
    assert not b.list_admin_passkeys()
    for node in nodes:
        asyncio.run(node.peer.client.aclose())
