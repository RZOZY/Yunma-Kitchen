"""Administrator credentials, short-lived ceremonies and WebAuthn verification."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from urllib.parse import quote, urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from . import db, token_crypto
from .discord_auth import get_discord_api_base, get_discord_authorize_url, is_oauth_prefetch
from .identity import identity
from .request_origin import same_origin_write

TOTP_AAD = "admin_totp_v1"
USER_ID = b"egg-admin-1"
PREFIX = "/__zy/admin/auth"
NO_STORE = {"Cache-Control": "no-store"}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(value: str, limit=65536) -> bytes:
    if not isinstance(value, str) or len(value) > limit or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid base64url")
    result = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if b64(result) != value:
        raise ValueError("non-canonical base64url")
    return result


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
    return "$".join(("pbkdf2_sha256", "600000", b64(salt), b64(digest)))


def verify_password(password: str, encoded: str, fallback="") -> bool:
    if not password or len(password) > 4096:
        return False
    if not encoded:
        return hmac.compare_digest(password.encode(), fallback.encode())
    try:
        scheme, cost, salt, expected = encoded.split("$")
        if scheme != "pbkdf2_sha256" or cost != "600000":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), unb64(salt), 600000)
        return hmac.compare_digest(digest, unb64(expected))
    except ValueError:
        return False


def sign(secret: bytes, purpose: str, expires: int, **fields) -> str:
    data = dict(fields, purpose=purpose, exp=expires, nonce=secrets.token_urlsafe(24))
    payload = b64(json.dumps(data, separators=(",", ":")).encode())
    return payload + "." + b64(hmac.digest(secret, b"admin-v2:" + payload.encode(), "sha256"))


def read_token(secret: bytes, token: str, purpose: str) -> dict:
    try:
        payload, signature = token.split(".")
        if len(payload) > 4096 or not hmac.compare_digest(
            hmac.digest(secret, b"admin-v2:" + payload.encode(), "sha256"), unb64(signature, 64)
        ):
            return {}
        data = json.loads(unb64(payload))
        if data["purpose"] == purpose and data["exp"] > time.time():
            return data
    except (KeyError, ValueError, TypeError):
        pass
    return {}


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def totp_code(secret: str, now: float | None = None) -> str:
    counter = int((time.time() if now is None else now) // 30)
    digest = hmac.digest(base64.b32decode(secret), counter.to_bytes(8, "big"), "sha1")
    offset = digest[-1] & 15
    return f"{(int.from_bytes(digest[offset:offset+4], 'big') & 0x7fffffff) % 1000000:06d}"


def verify_totp(secret: str, code: str, now=None) -> int:
    step = int((time.time() if now is None else now) // 30)
    if secret and isinstance(code, str) and re.fullmatch("[0-9]{6}", code):
        for i in (step, step - 1, step + 1):
            if i >= 0 and hmac.compare_digest(totp_code(secret, i * 30), code):
                return i
    raise ValueError("invalid code")


def _gf_mul(a, b):
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = (a << 1) ^ (0x11d if a & 128 else 0)
        b >>= 1
    return result


def _ecc(words, degree):
    generator, root = [1], 1
    for _ in range(degree):
        generator.append(0)
        for j in range(len(generator) - 1, 0, -1):
            generator[j] ^= _gf_mul(generator[j-1], root)
        root = _gf_mul(root, 2)
    remainder = [0] * degree
    for word in words:
        factor = word ^ remainder.pop(0)
        remainder.append(0)
        for j in range(degree):
            remainder[j] ^= _gf_mul(factor, generator[j+1])
    return remainder


def _bch(value, poly, bits):
    rem = value << bits
    while rem.bit_length() >= poly.bit_length():
        rem ^= poly << (rem.bit_length() - poly.bit_length())
    return (value << bits) | rem


def qr_svg(text: str) -> str:
    """QR Model 2, byte mode, level L, versions 1..9, mask 0."""
    raw = text.encode("utf-8")
    for version, size in enumerate((19, 34, 55, 80, 108, 136, 156, 194, 232), 1):
        if len(raw) + 2 <= size:
            break
    else:
        raise ValueError("OTP URI too long")
    words = list(((0x400 | len(raw)) << (len(raw)*8 + 4) |
                  (int.from_bytes(raw, "big") << 4)).to_bytes(len(raw)+2, "big"))
    words.extend((236, 17)[i % 2] for i in range(size - len(words)))
    blocks = 1 if version < 6 else 2
    parts = [words[i:i+size//blocks] for i in range(0, size, size//blocks)]
    degree = (7, 10, 15, 20, 26, 18, 20, 24, 30)[version-1]
    interleaved = [w for group in (parts, [_ecc(p, degree) for p in parts])
                   for column in zip(*group) for w in column]
    bits = iter((word >> j) & 1 for word in interleaved for j in reversed(range(8)))
    n = 17 + 4*version
    grid = [[None]*n for _ in range(n)]
    for i in range(n):
        grid[i][6] = grid[6][i] = int(i % 2 == 0)
    for cx, cy in ((3, 3), (n-4, 3), (3, n-4)):
        for y in range(max(0, cy-4), min(n, cy+5)):
            for x in range(max(0, cx-4), min(n, cx+5)):
                grid[y][x] = int(max(abs(x-cx), abs(y-cy)) not in (2, 4))
    centers = [] if version == 1 else ([6, n-7] if version < 7 else [6, n//2, n-7])
    for cx in centers:
        for cy in centers:
            if (cx, cy) in ((6, 6), (6, n-7), (n-7, 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    grid[cy+dy][cx+dx] = int(max(abs(dx), abs(dy)) != 1)
    if version >= 7:
        code = _bch(version, 0x1f25, 12)
        for i in range(18):
            a, b = n-11 + i % 3, i//3
            grid[a][b] = grid[b][a] = (code >> i) & 1
    fmt = _bch(8, 0x537, 10) ^ 0x5412
    for i in range(15):
        bit = (fmt >> i) & 1
        if i < 8:
            grid[i if i < 6 else i+1][8] = grid[8][n-1-i] = bit
        else:
            grid[8][7 if i == 8 else 14-i] = grid[n-15+i][8] = bit
    grid[n-8][8] = 1
    right, upward = n-1, True
    while right > 0:
        if right == 6:
            right = 5
        for y in (reversed(range(n)) if upward else range(n)):
            for x in (right, right-1):
                if grid[y][x] is None:
                    grid[y][x] = next(bits, 0) ^ int((x+y) % 2 == 0)
        upward = not upward
        right -= 2
    path = "".join(f"M{x+4},{y+4}h1v1h-1z" for y, row in enumerate(grid) for x, v in enumerate(row) if v)
    return (f'<svg viewBox="0 0 {n+8} {n+8}" xmlns="http://www.w3.org/2000/svg" shape-rendering="crispEdges">'
            f'<rect width="100%" height="100%" fill="white"/><path fill="black" d="{path}"/></svg>')


def totp_setup():
    secret = base64.b32encode(secrets.token_bytes(20)).decode()
    issuer = quote("雲妈小锅饭")
    uri = f"otpauth://totp/{issuer}:Admin?secret={secret}&issuer={issuer}&algorithm=SHA1&digits=6&period=30"
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": qr_svg(uri)}


def _cbor(raw: bytes):
    """Bounded, definite-length CBOR for none attestation and COSE keys."""
    pos = 0

    def take(n):
        nonlocal pos
        if pos + n > len(raw):
            raise ValueError("truncated CBOR")
        pos += n
        return raw[pos-n:pos]

    def item(depth):
        if depth > 8:
            raise ValueError("CBOR nesting")
        major, val = divmod(take(1)[0], 32)
        if val >= 28 or major > 5:
            raise ValueError("unsupported CBOR")
        if val >= 24:
            val = int.from_bytes(take(1 << (val-24)), "big")
        if major < 2:
            return val if major == 0 else -1-val
        if major < 4:
            return take(val) if major == 2 else take(val).decode("utf-8")
        if val > 128:
            raise ValueError("oversized container")
        if major == 4:
            return [item(depth+1) for _ in range(val)]
        obj = {}
        for _ in range(val):
            key = item(depth+1)
            if not isinstance(key, (int, str, bytes)) or key in obj:
                raise ValueError("invalid map key")
            obj[key] = item(depth+1)
        return obj

    result = item(0)
    if pos != len(raw) or not isinstance(result, dict):
        raise ValueError("invalid CBOR map")
    return result


def _public_key(cose):
    if (cose[1], cose[3]) == (2, -7) and cose[-1] == 1:
        x, y = cose[-2], cose[-3]
        if len(x) == len(y) == 32:
            return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + x + y)
    if (cose[1], cose[3]) == (3, -257):
        n, e = cose[-1], cose[-2]
        if isinstance(n, bytes) and isinstance(e, bytes) and len(e) <= 4 and 256 <= len(n) <= 512:
            modulus = int.from_bytes(n, "big")
            if modulus.bit_length() >= 2048:
                return rsa.RSAPublicNumbers(int.from_bytes(e, "big"), modulus).public_key()
    raise ValueError("unsupported public key")


def _ceremony(credential, ticket, register=False):
    if credential.get("type", "public-key") != "public-key":
        raise ValueError("invalid credential type")
    cid = credential.get("rawId") or credential["id"]
    if credential.get("id", cid) != cid or len(unb64(cid, 1400)) > 1023:
        raise ValueError("invalid credential ID")
    response = credential["response"]
    raw = unb64(response["clientDataJSON"], 8192)
    client = json.loads(raw)
    if (client["type"] != ("webauthn.create" if register else "webauthn.get")
            or client["challenge"] != ticket["chal"] or client["origin"] != ticket["origin"]
            or client.get("crossOrigin", False) or "topOrigin" in client):
        raise ValueError("wrong ceremony")
    if register:
        att = _cbor(unb64(response["attestationObject"]))
        if att["fmt"] != "none" or att["attStmt"] != {}:
            raise ValueError("expected none attestation")
        data = att["authData"]
    else:
        data = unb64(response["authenticatorData"])
        if response.get("userHandle") and unb64(response["userHandle"]) != USER_ID:
            raise ValueError("wrong user")
    if (not isinstance(data, bytes) or len(data) < 37
            or data[:32] != hashlib.sha256(ticket["rp_id"].encode()).digest()):
        raise ValueError("wrong relying party")
    flags = data[32]
    if (not flags & 1 or (ticket.get("uv") == "required" and not flags & 4)
            or (flags & 16 and not flags & 8) or bool(flags & 64) != register
            or flags & 128 or (not register and len(data) != 37)):
        raise ValueError("invalid authenticator flags")
    return cid, raw, data, int.from_bytes(data[33:37], "big")


def registration(credential, ticket):
    cid, _, data, count = _ceremony(credential, ticket, register=True)
    end = 55 + int.from_bytes(data[53:55], "big")
    if end >= len(data) or data[55:end] != unb64(cid):
        raise ValueError("credential ID mismatch")
    cose = _cbor(data[end:])
    key = _public_key(cose).public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    transports = credential["response"].get("transports") or credential.get("transports") or []
    if not transports:
        transports = {"platform": ["internal"], "platform_compat": ["internal", "hybrid"]}.get(
            ticket.get("attachment"), [])
    allowed = ("ble", "usb", "nfc", "internal", "hybrid", "smart-card")
    return dict(id=cid, name=ticket["name"], alg=cose[3], sign_count=count,
                public_key_b64=base64.b64encode(key).decode(),
                transports_json=json.dumps([x for x in allowed if x in transports]))


def assertion(store, credential, ticket):
    cid, raw, data, count = _ceremony(credential, ticket)
    row = store.get_admin_passkey(cid)
    if not row:
        raise ValueError("unknown credential")
    key = serialization.load_der_public_key(base64.b64decode(row["public_key_b64"]))
    signature = unb64(credential["response"]["signature"], 1024)
    signed = data + hashlib.sha256(raw).digest()
    if row["alg"] == -7 and isinstance(key, ec.EllipticCurvePublicKey):
        key.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
    elif row["alg"] == -257 and isinstance(key, rsa.RSAPublicKey):
        key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
    else:
        raise ValueError("algorithm mismatch")
    return row, count


def methods(state):
    return (["totp"] if state.get("admin_totp_secret_enc", "").strip() else []) + (
        ["passkey"] if state["has_passkey"] == "1" else [])


def cookie(resp, name, value, ttl, secure):
    resp.set_cookie(name, value, max_age=ttl, secure=secure, httponly=True, samesite="lax", path="/")


def issue_stepup(resp, secret, token, secure, exp=None):
    exp = exp or int(time.time()) + 600
    cookie(resp, "gw_stepup", sign(secret, "stepup", exp, admin_tok_hash=token_hash(token)), 600, secure)
    return exp


def stepup_until(request, secret):
    token = request.cookies.get("gw_admin", "")
    data = read_token(secret, request.cookies.get("gw_stepup", ""), "stepup")
    if token and data.get("admin_tok_hash") == token_hash(token):
        return data["exp"]
    return 0


def failure(message="验证失败或凭证已失效", code=401):
    return JSONResponse({"success": False, "message": message}, status_code=code, headers=NO_STORE)


def missing():
    return JSONResponse({"error": "not found"}, status_code=404)


def success(**fields):
    return JSONResponse({"success": True, **fields}, headers=NO_STORE)


def options(keys, ticket, register):
    result = {"challenge": ticket["chal"], "timeout": 60000}
    creds = [{"type": "public-key", "id": k["id"]} for k in keys]
    if register:
        attachment = ticket.get("attachment", "platform")
        selection = {"residentKey": "preferred", "userVerification": "required" if attachment == "platform" else "preferred"}
        if attachment in ("platform", "platform_compat"):
            selection.update(residentKey="discouraged", requireResidentKey=False)
        if attachment in ("platform", "cross-platform"):
            selection["authenticatorAttachment"] = attachment
        result.update(
            rp={"name": "雲妈小锅饭 Admin", "id": ticket["rp_id"]},
            user={"id": b64(USER_ID), "name": f"admin@{ticket['rp_id']}", "displayName": "雲妈管理员"},
            pubKeyCredParams=[{"type": "public-key", "alg": alg} for alg in (-7, -257)],
            attestation="none", authenticatorSelection=selection,
            excludeCredentials=creds,
        )
    else:
        result.update(rpId=ticket["rp_id"], userVerification="preferred",
                      allowCredentials=[dict(c, transports=k["transports"]) for c, k in zip(creds, keys)])
    return {"publicKey": result}


class AdminAuth:
    """Gateway adapter. All durable state and replay checks belong to the selected store."""

    def __init__(self, gw):
        self.gw = gw
        app = gw.app
        app.get(PREFIX + "/public-options")(self.public_options)
        app.get(PREFIX + "/config")(self.config)
        app.get("/auth/discord/admin-login")(self.discord_start)
        app.get("/auth/discord/admin-bind")(self.discord_bind)
        app.get("/auth/discord/admin-callback")(self.discord_callback)
        app.delete(PREFIX + "/passkey/{cred_id}")(self.delete_key)
        for path in ("password", "discord", "revoke-sessions", "totp/setup", "totp/enable", "totp/disable",
                     "2fa/totp", "stepup/totp", "passkey/register/options", "passkey/register/verify",
                     "passkey/login/options", "passkey/login/verify", "stepup/passkey/options", "stepup/passkey/verify"):
            app.post(PREFIX + "/" + path)(self.post)

    def origin(self, request):
        scheme = "https" if self.gw._is_https_request(request) else "http"
        return f"{scheme}://{request.headers['host'].lower()}"

    def read(self, request, name, purpose):
        return read_token(self.gw._admin_secret(), request.cookies.get(name, ""), purpose)

    def ticket(self, resp, request, cookie_name, purpose, **fields):
        value = sign(self.gw._admin_secret(), purpose, int(time.time())+300, **fields)
        cookie(resp, cookie_name, value, 300, self.gw._is_https_request(request))

    def first_factor(self, request, state, via, trust, *, legacy_portal=False):
        ver = int(state["admin_sessions_ver"])
        available = methods(state)
        if via == "discord":
            resp = RedirectResponse("/login?pre_2fa=1" if available else "/admin", 302, headers=NO_STORE)
        elif available:
            resp = success(requires_2fa=True, methods=available)
        else:
            resp = success(requires_2fa=False, uid=1)
        if available:
            self.ticket(resp, request, "gw_pre2fa", "pre2fa", ver=ver, via=via, trust=trust,
                        origin=self.origin(request), discord_id=state["admin_discord_id"] if via == "discord" else "")
        else:
            self.gw._issue_admin_cookie(resp, secure=self.gw._is_https_request(request), ver=ver,
                                        trust_device=trust, stepup=not legacy_portal)
        return resp

    def refresh(self, request, resp, ver, *, trust=None, mfa=True, stepup=True):
        if trust is None:
            trust = self.read(request, "gw_admin", "session").get("trust", False)
        self.gw._issue_admin_cookie(resp, secure=self.gw._is_https_request(request), ver=ver,
                                    trust_device=trust, mfa=mfa, stepup=stepup)
        return resp

    def require_stepup(self, request):
        available = methods(db.get_store().admin_state())
        if available and not stepup_until(request, self.gw._admin_secret()):
            return JSONResponse({"error": "stepup_required", "message": "高危操作需要二次验证（Passkey 或 6 位动态码）",
                                 "methods": available}, status_code=428, headers=NO_STORE)
        return None

    def public_entry(self, request):
        return (self.gw._is_admin_entry(request, check_cookie=False) or
                (self.gw._is_portal_login_allowed(request) and
                 self.read(request, "gw_pre2fa", "pre2fa").get("origin") == self.origin(request)))

    async def public_options(self, request: Request):
        if not self.public_entry(request):
            return missing()
        state = db.get_store().admin_state()
        available = methods(state)
        resp = JSONResponse(dict(has_passkey="passkey" in available, has_totp="totp" in available,
                                 has_discord_admin=bool(state["admin_discord_id"]), two_fa_enabled=bool(available),
                                 discord_login_url="/auth/discord/admin-login"), headers=NO_STORE)
        ctx = (request.cookies.get("zy_admin_oauth_ctx") or "").strip()
        if not (16 <= len(ctx) <= 128 and ctx.isascii()):
            cookie(resp, "zy_admin_oauth_ctx", secrets.token_urlsafe(24), 86400 * 30, self.gw._is_https_request(request))
        return resp

    async def config(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        store = db.get_store()
        state = store.admin_state()
        from .identity import member_token
        admin_ref = f"@{state['admin_discord_username']}" if state["admin_discord_username"] else (member_token(state["admin_discord_id"]) if state["admin_discord_id"] else "")
        return JSONResponse(dict(
            admin_host=self.gw.GATEWAY_ADMIN_HOST or self.gw._host_of(request),
            has_custom_password=bool(state["admin_password_hash"]),
            admin_discord_id=admin_ref,
            admin_discord_username=state["admin_discord_username"], totp_enabled="totp" in methods(state),
            passkeys=store.list_admin_passkeys(), two_fa_active=bool(methods(state)),
            stepup_valid_until=stepup_until(request, self.gw._admin_secret()),
            trusted_sessions_ver=int(state["admin_sessions_ver"])), headers=NO_STORE)

    async def delete_key(self, request: Request, cred_id: str):
        if deny := self.gw._require_admin_api(request) or self.require_stepup(request):
            return deny
        store = db.get_store()
        try:
            ver = store.admin_change(int(store.get_setting("admin_sessions_ver")), remove_key=cred_id, bump=True)
        except ValueError:
            return failure("Passkey 不存在", 404)
        await store.peer.sync_admin(notify=True)
        return self.refresh(request, success(), ver)

    async def post(self, request: Request):
        route = request.scope["route"].path.removeprefix(PREFIX + "/")
        public = route in ("2fa/totp", "passkey/login/options", "passkey/login/verify")
        gw = self.gw
        if public:
            if not self.public_entry(request):
                return missing()
            if not same_origin_write(request, self.origin(request)):
                return failure("拒绝跨源请求", 403)
        elif deny := gw._require_admin_api(request):
            return deny
        rate = gw._client_ip(request) + ":admin-mfa"
        if gw._login_blocked(rate):
            return failure("验证次数过多，请稍后重试", 429)
        if public and route.endswith("/options"):
            bucket = rate + ":options"
            if gw._login_blocked(bucket):
                return failure("请求次数过多，请稍后重试", 429)
            gw._login_fail(bucket)
        try:
            raw = await request.body()
            body = json.loads(raw) if raw else {}
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            return failure("请求格式错误", 400)
        store = db.get_store()
        if store.peer.enabled and (route.endswith(("/verify", "/totp")) or route == "totp/enable"):
            # Only a signed ceremony can cause network work on a public login route.
            if public and not (self.read(request, "gw_wa_chal", "wa_login") if route.endswith("/verify")
                               else self.read(request, "gw_pre2fa", "pre2fa")):
                gw._login_fail(rate)
                return failure()
            await store.peer.sync_admin()
        state = store.admin_state()
        ver = int(state["admin_sessions_ver"])
        if not public and not gw._admin_cookie_ok(request):
            return failure()
        if not public and not route.startswith("stepup/") and route != "revoke-sessions":
            if deny := self.require_stepup(request):
                return deny
        try:
            if "passkey/" in route or route in ("2fa/totp", "stepup/totp", "totp/enable"):
                resp = self.factor(request, route, body, store, state, ver)
            else:
                resp = await self.manage(request, route, body, store, state, ver)
        except (ValueError, KeyError, TypeError, AttributeError, InvalidSignature, OverflowError, RecursionError):
            gw._login_fail(rate)
            resp = failure()
        if route.endswith("/verify"):
            resp.delete_cookie("gw_wa_chal", secure=gw._is_https_request(request), httponly=True)
        if resp.status_code == 200 and route.endswith(("/totp", "/verify", "/enable")):
            gw._login_success(rate)
            gw._login_success(rate + ":options")
            if public:
                resp.delete_cookie("gw_pre2fa", secure=gw._is_https_request(request), httponly=True)
        if resp.status_code == 200 and not route.endswith("/options"):
            await store.peer.sync_admin(notify=True)
        return resp

    async def manage(self, request, route, body, store, state, ver):
        elevated = bool(stepup_until(request, self.gw._admin_secret()))
        if route == "password":
            password = body.get("new_password")
            if not isinstance(password, str) or not 10 <= len(password) <= 4096:
                return failure("密码长度须为 10 至 4096 个字符", 400)
            encoded = state["admin_password_hash"]
            if not elevated and not await asyncio.to_thread(
                verify_password, body.get("current_password", ""), encoded, "" if encoded else self.gw._admin_password()
            ):
                raise ValueError("incorrect password")
            digest = await asyncio.to_thread(hash_password, password)
            ver = store.admin_change(ver, {"admin_password_hash": digest}, bump=True)
            return self.refresh(request, success(), ver, mfa=bool(methods(state)))
        if route == "discord":
            from .identity import resolve
            try:
                target_raw = body.get("target") or body.get("member_ref") or body.get("admin_discord_id") or body.get("public_code") or ""
                did = resolve(store, target_raw)
            except ValueError as exc:
                return failure(str(exc), 400)
            if did and not re.fullmatch(r"[1-9][0-9]{0,19}", did):
                return failure("Discord ID 格式错误", 400)
            name = str(body.get("admin_discord_username") or "").strip()[:128] if did else ""
            if did and not name:
                u = store.get_discord_user(did)
                if u:
                    name = u.get("username") or ""
            store.admin_change(ver, {"admin_discord_id": did, "admin_discord_username": name})
            return success()
        if route == "totp/setup":
            setup = totp_setup()
            enc = token_crypto.encrypt_secret(setup["secret"], aad=TOTP_AAD)
            store.admin_change(ver, {"admin_totp_pending_enc": enc})
            return JSONResponse(setup, headers=NO_STORE)
        if route == "totp/disable":
            ver = store.admin_change(ver, {"admin_totp_secret_enc": "", "admin_totp_pending_enc": ""}, bump=True)
            return self.refresh(request, success(), ver, mfa=bool(methods(state)))
        if route == "revoke-sessions":
            ver = store.admin_change(ver, bump=True)
            # Revocation alone is never proof of another factor.
            return self.refresh(request, success(trusted_sessions_ver=ver), ver,
                                mfa=bool(methods(state)), stepup=False)
        return missing()

    def factor(self, request, route, body, store, state, ver):
        pre = self.read(request, "gw_pre2fa", "pre2fa")
        origin = self.origin(request)
        if (pre.get("ver") != ver or pre.get("origin") != origin or
                (pre.get("via") == "discord" and pre.get("discord_id") != state["admin_discord_id"])):
            pre = {}
        session = request.cookies.get("gw_admin", "")
        stepup = route.startswith("stepup/")
        register = route.startswith("passkey/register/")
        secure = self.gw._is_https_request(request)
        result = {}
        if "passkey/" in route:
            purpose = "wa_reg" if register else "wa_stepup" if stepup else "wa_login"
            host = self.gw._host_of(request)
            if not secure and host not in ("127.0.0.1", "localhost", "::1"):
                return failure("Passkey 需要 HTTPS 或 localhost", 400)
            binding = token_hash(session) if register or stepup else ""
            if route.endswith("/options"):
                keys = store.list_admin_passkeys()
                if not register and not keys:
                    return failure("尚未注册 Passkey", 400)
                name = str(body.get("name") or "Passkey").strip()[:80] or "Passkey"
                fields = dict(ver=ver, chal=secrets.token_urlsafe(32), rp_id=host, origin=origin,
                              name=name, admin_tok_hash=binding)
                if register:
                    attachment = str(body.get("attachment") or "platform").strip().lower()
                    if attachment not in ("platform", "platform_compat", "cross-platform", "any"):
                        return failure("无效的验证器类型", 400)
                    fields.update(attachment=attachment, uv="required" if attachment == "platform" else "preferred")
                resp = JSONResponse(options(keys, fields, register), headers=NO_STORE)
                self.ticket(resp, request, "gw_wa_chal", purpose, **fields)
                return resp
            ticket = self.read(request, "gw_wa_chal", purpose)
            if (ticket.get("origin") != origin or ticket["rp_id"] != host or ticket["ver"] != ver
                    or ticket["admin_tok_hash"] != binding):
                raise ValueError("invalid challenge")
            if register:
                key = registration(body["credential"], ticket)
                ver = store.admin_change(ver, add_key=key, bump=True, ticket=ticket)
                result["passkey"] = next(k for k in store.list_admin_passkeys() if k["id"] == key["id"])
            else:
                store.admin_change(ver, ticket=ticket, pre_ticket=pre if not stepup else None,
                                   assertion=assertion(store, body["credential"], ticket))
        else:
            enable = route == "totp/enable"
            if route == "2fa/totp" and not pre:
                raise ValueError("missing first factor")
            field = "admin_totp_pending_enc" if enable else "admin_totp_secret_enc"
            encrypted = state[field]
            secret = token_crypto.decrypt_secret(encrypted, aad=TOTP_AAD)
            step = verify_totp(secret, body.get("code"))
            changes = {"admin_totp_secret_enc": encrypted, "admin_totp_pending_enc": ""} if enable else {}
            ver = store.admin_change(ver, changes, otp=(field, encrypted, step), bump=enable,
                                     ticket=pre if route == "2fa/totp" else None)
        if stepup:
            exp = int(time.time()) + 600
            resp = success(stepup_valid_until=exp)
            issue_stepup(resp, self.gw._admin_secret(), session, secure, exp)
            return resp
        trust = None if register or route == "totp/enable" else body.get("trust_device", pre.get("trust")) is True
        return self.refresh(request, success(**result), ver, trust=trust)


    async def discord_start(self, request: Request, trust_device: bool = False):
        if not self.public_entry(request):
            return missing()
        return self.start_oauth(request, "admin_login", trust_device)

    async def discord_bind(self, request: Request):
        if deny := self.gw._require_admin_api(request) or self.require_stepup(request):
            if "text/html" in (request.headers.get("accept") or "").lower():
                if deny.status_code == 428:
                    return RedirectResponse("/admin?tab=admin-security&error=" + quote("请先完成二次验证后再绑定 Discord"), 302, headers=NO_STORE)
                if deny.status_code == 401:
                    return self.oauth_error("登录已过期，请重新登录")
            return deny
        return self.start_oauth(request, "admin_bind", False)

    @staticmethod
    def oauth_error(message):
        return RedirectResponse("/login?error=" + quote(message), 302, headers=NO_STORE)

    def callback_url(self, request):
        local = self.gw._host_of(request) in ("127.0.0.1", "localhost", "::1")
        return self.origin(request) + ("/auth/discord/callback" if local else "/auth/discord/admin-callback")

    def start_oauth(self, request, mode, trust):
        store = db.get_store()
        state = store.admin_state()
        cid = store.get_setting("discord_client_id")
        if not cid or not store.get_setting("discord_client_secret"):
            return self.oauth_error("尚未配置 Discord OAuth2")
        if mode == "admin_login" and not state["admin_discord_id"]:
            return self.oauth_error("尚未绑定管理员 Discord 账号")
        uri = self.callback_url(request)
        binding = secrets.token_urlsafe(32)
        ctx = (request.cookies.get("zy_admin_oauth_ctx") or "").strip()
        has_ctx = 16 <= len(ctx) <= 128 and ctx.isascii()
        if not has_ctx:
            ctx = secrets.token_urlsafe(24)
        signed = sign(self.gw._admin_secret(), "discord", int(time.time())+300, mode=mode,
                      trust=trust, ver=int(state["admin_sessions_ver"]), redirect_uri=uri,
                      binding=token_hash(binding), ctx_hash=token_hash(ctx),
                      admin_tok_hash=token_hash(request.cookies.get("gw_admin", "")) if mode == "admin_bind" else "")
        oauth_state = "admin." + signed
        url = get_discord_authorize_url() + "?" + urlencode(dict(client_id=cid, redirect_uri=uri,
            response_type="code", scope="identify", state=oauth_state))
        resp = RedirectResponse(url, 302, headers=NO_STORE)
        if not has_ctx:
            cookie(resp, "zy_admin_oauth_ctx", ctx, 86400 * 30, self.gw._is_https_request(request))
        cookie(resp, "zy_admin_oauth_" + token_hash(oauth_state), binding, 300, self.gw._is_https_request(request))
        return resp

    async def discord_callback(self, request: Request, code: str = "", state: str = "", error: str = ""):
        gw = self.gw
        if not gw._is_admin_entry(request):
            return missing()
        if is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers=NO_STORE)
        name = "zy_admin_oauth_" + token_hash(state)
        ticket = read_token(gw._admin_secret(), state.removeprefix("admin."), "discord")
        uri = self.callback_url(request)
        cookie_ok = hmac.compare_digest(ticket.get("binding", ""), token_hash(request.cookies.get(name, ""))) or (
            bool(ticket.get("ctx_hash"))
            and hmac.compare_digest(ticket["ctx_hash"], token_hash(request.cookies.get("zy_admin_oauth_ctx", "")))
        )
        if (error or not code.strip() or ticket.get("redirect_uri") != uri
                or self.origin(request) + request.url.path != uri
                or not cookie_ok):
            return self.oauth_error("授权已失效")
        binding = ticket["mode"] == "admin_bind"
        if binding:
            if deny := gw._require_admin_api(request):
                if "text/html" in (request.headers.get("accept") or "").lower() and deny.status_code == 401:
                    return self.oauth_error("登录已过期，请重新登录")
                return deny
            if ticket["admin_tok_hash"] != token_hash(request.cookies.get("gw_admin", "")):
                return self.oauth_error("会话已变更")
        store = db.get_store()
        if gw._client is None:
            return self.oauth_error("网关尚未就绪")
        await store.peer.sync_admin()
        try:
            store.admin_change(ticket["ver"], ticket=ticket)
            await store.peer.sync_admin(notify=True)
            client = gw._client
            response = await client.post(get_discord_api_base() + "/oauth2/token", data={
                "client_id": store.get_setting("discord_client_id"),
                "client_secret": store.get_setting("discord_client_secret"),
                "grant_type": "authorization_code", "code": code, "redirect_uri": uri,
            }, timeout=12.0)
            if response.status_code != 200:
                raise ValueError()
            token = response.json()["access_token"]
            response = await client.get(get_discord_api_base() + "/users/@me",
                                        headers={"Authorization": f"Bearer {token}"}, timeout=10.0)
            if response.status_code != 200:
                raise ValueError()
            user = response.json()
            did = str(user["id"])
            if not re.fullmatch(r"[1-9][0-9]{0,19}", did):
                raise ValueError()
            current = store.admin_state()
            if int(current["admin_sessions_ver"]) != ticket["ver"]:
                raise ValueError()
            if binding:
                store.admin_change(ticket["ver"], {"admin_discord_id": did,
                    "admin_discord_username": str(user.get("username") or "")[:128]})
                await store.peer.sync_admin(notify=True)
                resp = RedirectResponse("/admin?tab=admin-security&discord_bound=1", 302, headers=NO_STORE)
            elif hmac.compare_digest(did.encode(), current["admin_discord_id"].encode()):
                resp = self.first_factor(request, current, "discord", ticket["trust"])
            else:
                logging.getLogger(__name__).warning("Admin Discord identity mismatch from %s", gw._client_ip(request))
                resp = self.oauth_error("非授权管理员Discord账号")
        except (ValueError, AttributeError, TypeError, KeyError, httpx.HTTPError):
            resp = self.oauth_error("Discord 授权验证失败")
        resp.delete_cookie(name, secure=gw._is_https_request(request), httponly=True)
        return resp
