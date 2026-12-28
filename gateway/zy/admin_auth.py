"""Administrator credentials, short-lived ceremonies and WebAuthn verification."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import os
from functools import lru_cache
import re
import secrets
import time
from urllib.parse import quote, urlencode, urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from starlette.middleware import Middleware
from starlette.requests import HTTPConnection

from . import db, discord_auth, token_crypto
from ._db.admin_settings import Last2FAProtected
from .discord_auth import get_discord_api_base, get_discord_authorize_url, is_oauth_prefetch
from .identity import identity
from .request_origin import same_origin_write

TOTP_AAD = "admin_totp_v1"
USER_ID = b"egg-admin-1"
PREFIX = "/__zy/admin/auth"
NO_STORE = {"Cache-Control": "no-store"}


LOOPBACK = ("127.0.0.1", "localhost", "::1")
HARDWARE = ("usb", "nfc", "ble", "smart-card")
BRIDGE_HEADERS = {**NO_STORE, "Referrer-Policy": "no-referrer"}
PORTAL_LEASE = "zy_portal_admin_lease"
_DEFAULT_PORTAL_SECRET = discord_auth._portal_secret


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
    except (KeyError, ValueError, TypeError, AttributeError):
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
    issuer = quote("雲猫小锅饭")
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
    transports = transport_hints(ticket["attachment"], transports)
    return dict(id=cid, name=ticket["name"], alg=cose[3], sign_count=count,
                public_key_b64=base64.b64encode(key).decode(),
                rp_id=ticket["rp_id"], attachment=ticket["attachment"],
                transports_json=json.dumps(transports))


def assertion(store, credential, ticket):
    cid, raw, data, count = _ceremony(credential, ticket)
    row = store.get_admin_passkey(cid)
    if (not row or (row["rp_id"] or ticket["admin_host"]) != ticket["rp_id"]
            or (not row["rp_id"] and ticket["rp_scope"] != "admin_host")
            or (ticket.get("filter_attachment") and row["attachment"] != ticket["filter_attachment"])
            or (row["attachment"] == "platform" and not data[32] & 4)):
        raise ValueError("credential RP or verification mismatch")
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


def transport_hints(attachment, transports):
    if attachment == "platform":
        return ["internal"]
    if attachment == "cross-platform":
        return [t for t in HARDWARE if t in transports] or list(HARDWARE)
    return [t for t in (*HARDWARE, "internal") if t in transports]


def options(keys, ticket, register):
    result = {"challenge": ticket["chal"], "timeout": 60000}
    creds = [{"type": "public-key", "id": k["id"]} for k in keys]
    if register:
        attachment = ticket.get("attachment", "platform")
        selection = {"residentKey": "preferred", "userVerification": ticket["uv"],
                     "authenticatorAttachment": attachment}
        if attachment == "platform":
            selection.update(residentKey="discouraged", requireResidentKey=False)
        result.update(
            rp={"name": "雲猫小锅饭 Admin", "id": ticket["rp_id"]},
            user={"id": b64(USER_ID), "name": f"admin@{ticket['rp_id']}", "displayName": "雲猫管理员"},
            pubKeyCredParams=[{"type": "public-key", "alg": alg} for alg in (-7, -257)],
            attestation="none", authenticatorSelection=selection,
            excludeCredentials=creds,
        )
    else:
        result.update(rpId=ticket["rp_id"], userVerification=ticket["uv"],
                      allowCredentials=[dict(c, transports=transport_hints(k["attachment"], k["transports"]))
                                        for c, k in zip(creds, keys)])
    return {"publicKey": result}


class AuthDenied(Exception):
    def __init__(self, response):
        self.response = response


async def auth_error(request, exc):
    if exc.response.status_code == 503 and getattr(request.state, "public_state4_ok", False):
        return missing()
    return exc.response


def unavailable():
    return JSONResponse({"ok": False, "code": "cluster_auth_unavailable", "message": "管理认证主站暂不可用"},
                        status_code=503, headers=NO_STORE)


def locked():
    return JSONResponse({"success": False, "code": "admin_locked", "message": "管理会话已闲置超时锁定，请重新验证"},
                        status_code=401, headers=NO_STORE)


def session_denied(request, *, html=False):
    if getattr(request.state, "auth_unavailable", False):
        return unavailable()
    if html:
        url = "/login?locked=1" if request.cookies.get("gw_admin") else "/login"
        return RedirectResponse(url, 302, headers=NO_STORE)
    return locked()


def lease_fields(data):
    return dict(lease_id=data["lease_id"], admin_ver=data.get("admin_ver", data.get("ver")),
                write_epoch=data["write_epoch"])


async def rpc(store, op, **payload):
    try:
        result = await store.peer.admin_auth_rpc(op, payload)
    except (OSError, RuntimeError, httpx.HTTPError):
        raise AuthDenied(unavailable()) from None
    if not isinstance(result, dict):
        raise AuthDenied(unavailable())
    if result.get("ok") is True:
        return result
    code = result.get("code")
    if code == Last2FAProtected.code:
        raise AuthDenied(JSONResponse({"success": False, "code": code, "message": Last2FAProtected.message},
                                      status_code=409, headers=NO_STORE))
    if code == "admin_locked" and op in ("verify_lease", "touch_lease", "verify_portal_admin", "create_portal_lease"):
        return None
    if code == "admin_auth_rejected" and op in ("admin_change", "consume_nonce", "create_lease"):
        raise ValueError("operation rejected")
    raise AuthDenied(unavailable())


async def auth_state(store, request=None):
    if request is not None and getattr(request.state, "public_state4_ok", False):
        return request.state.admin_state
    if store.peer.is_auth_primary():
        return store.admin_state()
    return (await rpc(store, "get_state"))["state"]


async def change(store, ver, updates=None, *, refresh_request=None, **fields):
    public = refresh_request is not None and getattr(refresh_request.state, "public_state4_ok", False)
    if public:
        fields["portal_refresh"] = refresh_request.state.portal_refresh
    result = await rpc(store, "admin_change", ver=ver, updates=updates or {}, **fields)
    if public:
        refresh_request.state.refreshed_lease = result["lease"]
    if store.peer.enabled and store.peer.is_auth_primary():
        await store.peer.sync_admin(notify=True)
    return result["ver"]


async def create_lease(request, ver, source, **fields):
    try:
        result = await rpc(db.get_store(), "create_lease", admin_ver=ver, source=source,
                           browser_bind_hash=request.state.browser_bind_hash, **fields)
    except ValueError:
        raise AuthDenied(locked()) from None
    return result["lease"]


def _local_session(store, fields):
    # Serialize the role decision with fencing and the local lease read.
    with store._lock:
        if not store.peer.is_auth_primary():
            return None
        return store.verify_admin_unlock_lease(**fields, allow_promoted=True), store.admin_state()


async def check_session(request, data):
    store = db.get_store()
    fields = lease_fields(data)
    local = await asyncio.to_thread(_local_session, store, fields)
    if local is None:
        result = await rpc(store, "verify_lease", **fields, allow_promoted=True)
        if not result:
            return
        lease = result["lease"]
        snapshot = result["snapshot"]
        state = {r["key"]: r["value"] for r in snapshot["system_settings"]}
        state["has_passkey"] = "1" if snapshot["admin_passkeys"] else "0"
    else:
        lease, state = local
    if (lease and lease["lease_id"] == fields["lease_id"] and lease["admin_ver"] == fields["admin_ver"]
            and 0 <= fields["write_epoch"] <= lease["write_epoch"]
            and lease["browser_bind_hash"] == request.state.browser_bind_hash
            and int(state["admin_sessions_ver"]) == data["ver"] and (data["mfa"] == 1 or not methods(state))):
        request.state.admin_lease = lease
        request.state.admin_methods = methods(state)
        request.state.discord_bound = bool(state.get("admin_discord_id", "").strip())


async def active_lease(request, data, *, touch=False):
    if not data.get("lease_id") or "write_epoch" not in data:
        return None
    store = db.get_store()
    fields = lease_fields(data)
    if store.peer.is_auth_primary() and not touch:
        lease = store.verify_admin_unlock_lease(**fields, allow_promoted=True)
    else:
        result = await rpc(store, "touch_lease" if touch else "verify_lease", **fields, allow_promoted=True)
        lease = result and result["lease"]
    if lease and lease["browser_bind_hash"] == request.state.browser_bind_hash:
        return lease
    return None


async def revoke(request, lease_id="", reason="manual_lock", *, portal_tok_hash=""):
    await rpc(db.get_store(), "revoke_lease", lease_id=lease_id,
              browser_bind_hash=request.state.browser_bind_hash, reason=reason, portal_tok_hash=portal_tok_hash)


def clear_admin_cookies(resp, secure):
    for name in ("gw_admin", "gw_csrf", "gw_stepup", PORTAL_LEASE):
        resp.delete_cookie(name, path="/", secure=secure, httponly=name != "gw_csrf", samesite="lax")
    return resp


@lru_cache(maxsize=1)
def _portal_file_secret(data_dir):
    return token_crypto.get_portal_secret()


def portal_secret():
    if discord_auth._portal_secret is not _DEFAULT_PORTAL_SECRET:
        return discord_auth._portal_secret()
    configured = os.getenv("GATEWAY_PORTAL_SECRET", "").strip()
    return configured.encode() if configured else _portal_file_secret(os.getenv("EGG_DATA_DIR", ""))


def portal_identity(request):
    # Same wire format as discord_auth, with a cached key and no legacy sv wildcard.
    token = request.cookies.get(discord_auth.PORTAL_COOKIE_NAME, "")
    if not token.isascii() or len(token) > 4096:
        return None
    try:
        encoded, signature = token.split(".")
        if not hmac.compare_digest(signature, hmac.digest(portal_secret(), encoded.encode(), "sha256").hex()):
            return None
        data = json.loads(unb64(encoded))
        did, sv, exp = data["did"], data["sv"], data["exp"]
        if ("typ" in data or not isinstance(did, str) or not did.strip() or type(sv) is not int or sv < 1
                or not math.isfinite(exp) or exp <= time.time()):
            return None
        return dict(did=did.strip(), sv=sv, portal_tok_hash=token_hash(token))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None


async def redeem_bridge(request, ticket, direction):
    proof = discord_auth.verify_portal_bridge_ticket(ticket, direction)
    invalid = JSONResponse({"ok": False, "error": "invalid_bridge_ticket", "detail": "直通票据无效、已过期或已被使用"},
                           status_code=403, headers=BRIDGE_HEADERS)
    if not proof or proof["browser_bind_hash"] != request.state.browser_bind_hash:
        raise AuthDenied(invalid)
    store = db.get_store()
    try:
        result = await rpc(store, "consume_nonce", admin_ver=proof["admin_ver"], ticket=proof)
    except ValueError:
        raise AuthDenied(invalid) from None
    # The primary captures this snapshot under the same writer lock as nonce consumption.
    # Never authorize from a separate, potentially stale standby read.
    snapshot = result["snapshot"]
    settings = {r["key"]: r["value"] for r in snapshot["system_settings"]}
    lease = next((r for r in snapshot["admin_unlock_leases"] if r["lease_id"] == proof["lease_id"]), None)
    if (not lease or lease["revoked_at"] or lease["expires_at"] <= time.time()
            or lease_fields(lease) != lease_fields(proof) or proof["write_epoch"] != result["write_epoch"]
            or lease["browser_bind_hash"] != proof["browser_bind_hash"]
            or lease["discord_id"] not in ("", proof["did"])
            or settings.get("admin_discord_id", "").strip() != proof["did"]
            or not store.is_admin_discord(proof["did"])):
        raise AuthDenied(invalid)
    return proof, lease


class LeaseMiddleware:
    """Keep peer I/O outside synchronous gateway guards, including WebSocket handshakes."""

    def __init__(self, app, auth):
        self.app, self.auth = app, auth

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        request = HTTPConnection(scope)
        path = scope["path"]
        if getattr(request.state, "public_state4_ok", False):
            return await self.app(scope, receive, send)
        admin_entry = (path.startswith(("/login", "/portal-", "/admin", "/__gateway", "/__zy/admin",
                                        "/api/token", "/auth/discord/admin-"))
                       or (path.rstrip("/") == "/auth/discord/callback"
                           and request.query_params.get("state", "").startswith("admin.")))
        entry = admin_entry or path in ("/", "/portal") or path.startswith(("/api/portal/", "/auth/discord/"))
        if not entry and path != "/auth/portal-bridge":
            return await self.app(scope, receive, send)

        browser = request.cookies.get("zy_browser_id", "")
        try:
            valid = len(unb64(browser, 43)) == 32
        except ValueError:
            valid = False
        if not valid:
            browser = secrets.token_urlsafe(32)
        request.state.browser_bind_hash = token_hash(browser)
        if admin_entry and request.cookies.get("gw_admin"):
            data = self.auth.read(request, "gw_admin", "session")
            if data.get("lease_id") and "write_epoch" in data:
                try:
                    await check_session(request, data)
                except AuthDenied:
                    request.state.auth_unavailable = True

        if valid or not entry or scope["type"] != "http":
            return await self.app(scope, receive, send)
        parent, admin, _, _ = self.auth.domains(request)
        shared = parent and parent not in LOOPBACK and admin.endswith("." + parent)
        domain = "." + parent if shared else None
        cookies = Response()
        cookies.set_cookie("zy_browser_id", browser, max_age=2592000, path="/", httponly=True,
                           samesite="lax", secure=bool(domain) or self.auth.gw._is_https_request(request),
                           domain=domain)

        async def send_with_browser(message):
            if message["type"] == "http.response.start" and message["status"] not in (204, 404):
                message["headers"].append((b"set-cookie", cookies.headers["set-cookie"].encode("latin1")))
            await send(message)

        await self.app(scope, receive, send_with_browser)


class AdminAuth:
    """Gateway adapter. All durable state and replay checks belong to the selected store."""

    def __init__(self, gw):
        self.gw = gw
        app = gw.app
        app.state.admin_auth = self
        # Append inside the already registered PublicDomainGuard.
        app.user_middleware.append(Middleware(LeaseMiddleware, auth=self))
        app.add_exception_handler(AuthDenied, auth_error)
        app.get(PREFIX + "/session")(self.session)
        app.post(PREFIX + "/touch")(self.session)
        app.post(PREFIX + "/lock")(self.lock)
        app.get(PREFIX + "/bridge-redeem")(self.bridge_redeem)
        app.get(PREFIX + "/public-options")(self.public_options)
        app.get(PREFIX + "/config")(self.config)
        app.get("/auth/discord/admin-login")(self.discord_start)
        app.get("/auth/discord/admin-bind")(self.discord_bind)
        app.get("/auth/discord/admin-callback")(self.discord_callback)
        app.delete(PREFIX + "/passkey/{cred_id}")(self.delete_key)
        for path in ("password", "discord", "revoke-sessions", "totp/setup", "totp/enable", "totp/disable",
                     "2fa/totp", "stepup/totp", "passkey/register/options", "passkey/register/verify",
                     "passkey/login/options", "passkey/login/verify", "stepup/passkey/options", "stepup/passkey/verify",
                     "passkey/stepup/options", "passkey/stepup/verify"):
            app.post(PREFIX + "/" + path)(self.post)

    def warm_public_guard(self):
        db.get_store()
        self.gw._admin_secret()
        portal_secret()

    async def verify_public_state4(self, request):
        browser = request.cookies.get("zy_browser_id", "")
        try:
            if len(unb64(browser, 43)) != 32:
                return False
        except ValueError:
            return False
        data = self.read(request, "gw_admin", "session")
        if (data.get("mfa") != 1 or not isinstance(data.get("lease_id"), str)
                or not data["lease_id"].strip() or type(data.get("ver")) is not int
                or type(data.get("write_epoch")) is not int or data["write_epoch"] < 0
                or not data.get("uid")):
            return False
        identity = portal_identity(request)
        if not identity or self.origin(request) != self.domains(request)[2]:
            return False
        fields = dict(**identity, browser_bind_hash=token_hash(browser), lease_id=data["lease_id"],
                      write_epoch=data["write_epoch"])
        # Never slide the idle deadline for a rejected cross-origin POST.
        touch = (request.scope.get("method") == "POST" and request.scope["path"] == PREFIX + "/touch"
                 and self.gw._check_admin_csrf(Request(request.scope)) is None)
        try:
            result = await rpc(db.get_store(), "verify_portal_admin", admin_ver=data["ver"], touch=touch, **fields)
        except AuthDenied:
            return False
        if not result or not result.get("lease") or not result.get("state"):
            return False
        state = result["state"]
        request.state.admin_lease = result["lease"]
        request.state.admin_session = data
        request.state.admin_state = state
        request.state.admin_methods = methods(state)
        request.state.discord_bound = bool(state.get("admin_discord_id", "").strip())
        request.state.browser_bind_hash = fields["browser_bind_hash"]
        request.state.portal_refresh = fields
        request.state.public_state4_ok = True
        return True

    def set_portal_lease(self, request, resp, lease):
        ttl = 7 * 86400
        token = sign(self.gw._admin_secret(), "portal_lease", int(time.time()) + ttl,
                     did=lease["discord_id"], sv=lease["portal_session_ver"],
                     browser_bind_hash=lease["browser_bind_hash"], **lease_fields(lease))
        cookie(resp, PORTAL_LEASE, token, ttl, self.gw._is_https_request(request))

    def origin(self, request):
        scheme = "https" if request.scope.get("scheme") == "wss" or self.gw._is_https_request(request) else "http"
        return f"{scheme}://{request.headers['host'].lower()}"

    def domains(self, request):
        """Return parent RP, admin host and the two exact origins for this deployment."""
        host = self.gw._host_of(request)
        origin = self.origin(request)
        if host in LOOPBACK:
            try:
                parsed = urlsplit(origin)
                if (parsed.username is not None or parsed.port == 0 or parsed.netloc != request.headers["host"].lower()
                        or "cf-connecting-ip" in request.headers or "cf-ray" in request.headers):
                    return "", "", "", ""
            except ValueError:
                return "", "", "", ""
            return host, host, origin, origin
        parent, admin = "yunmaomao.org", "admin.yunmaomao.org"
        public = "https://" + parent
        if host not in (parent, admin):
            admin = (self.gw.GATEWAY_ADMIN_HOST or "").lower()
            ec = getattr(self.gw, "edge_check", None)
            public = ec.public_base_url() if ec else db.get_store().get_setting("public_base_url", "").strip().rstrip("/").lower()
            if not public:
                if (not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+", admin)
                        or admin in LOOPBACK or admin == "yunmaomao.org"
                        or origin != "https://" + admin):
                    return "", "", "", ""
                return admin, admin, "", origin
            try:
                parsed = urlsplit(public)
                parent = parsed.hostname or ""
                if (not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+", parent)
                        or not re.fullmatch(r"[a-z0-9-]+(?:[.][a-z0-9-]+)+", admin)
                        or admin in LOOPBACK or admin == parent
                        or public != "https://" + parsed.netloc or parsed.username is not None
                        or parsed.port == 0 or parent in LOOPBACK or parent == "yunmaomao.org"):
                    return "", "", "", ""
            except ValueError:
                return "", "", "", ""
        admin_origin = "https://" + admin
        if origin not in (public, admin_origin):
            return "", "", "", ""
        return parent, admin, public, admin_origin

    def key_groups(self, request, keys):
        parent, admin, _, _ = self.domains(request)
        parent_keys = [k for k in keys if parent and k["rp_id"] == parent]
        legacy = [k for k in keys if admin and (not k["rp_id"] or k["rp_id"] == admin != parent)]
        return parent_keys, legacy

    def metadata(self, request, state, keys):
        parent_keys, legacy = self.key_groups(request, keys)
        lease = request.state.admin_lease if self.gw._admin_cookie_ok(request) else {}
        return dict(parent_rp_id=self.domains(request)[0], has_parent_passkey=bool(parent_keys),
                    has_legacy_passkey=bool(legacy), discord_bound=bool(state["admin_discord_id"]),
                    lease_expires_at=lease.get("expires_at", 0.0))

    def portal_location(self, request):
        parent, _, public, _ = self.domains(request)
        same = parent in LOOPBACK or bool(public and self.origin(request) == public)
        return dict(same_origin_portal=same, portal_url="/portal" if same else public + "/portal")

    async def session(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        lease = request.state.admin_lease
        if request.method == "POST" and not getattr(request.state, "public_state4_ok", False):
            lease = await active_lease(request, lease, touch=True)
            if not lease:
                return locked()
        return success(lease_expires_at=lease["expires_at"], remaining_seconds=max(0, int(lease["expires_at"]-time.time())),
                       discord_bound=request.state.discord_bound,
                       **self.portal_location(request))

    async def lock(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        return await self.gw.gateway_logout(request)

    async def bridge_redeem(self, request: Request, ticket: str = ""):
        if not self.gw._is_admin_entry(request, check_cookie=False) or self.origin(request) != self.domains(request)[3]:
            return missing()
        if is_oauth_prefetch(request.headers):
            return Response(status_code=204, headers=BRIDGE_HEADERS)
        proof, lease = await redeem_bridge(request, ticket, "portal_to_admin")
        request.state.redeemed_lease = lease
        resp = RedirectResponse("/admin/zy?tab=" + proof["target_tab"], 302, headers=BRIDGE_HEADERS)
        await self.gw._issue_admin_cookie(resp, request=request, secure=self.gw._is_https_request(request),
                                          mfa=True, ver=lease["admin_ver"], existing_lease_id=lease["lease_id"],
                                          stepup=False)
        return resp

    def read(self, request, name, purpose):
        return read_token(self.gw._admin_secret(), request.cookies.get(name, ""), purpose)

    def ticket(self, resp, request, cookie_name, purpose, **fields):
        value = sign(self.gw._admin_secret(), purpose, int(time.time())+300, **fields)
        cookie(resp, cookie_name, value, 300, self.gw._is_https_request(request))

    async def first_factor(self, request, state, via, trust, *, legacy_portal=False):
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
            await self.gw._issue_admin_cookie(resp, request=request, source="portal_token" if legacy_portal else via,
                                              secure=self.gw._is_https_request(request), ver=ver,
                                              trust_device=trust, stepup=not legacy_portal)
        return resp

    async def refresh(self, request, resp, ver, *, trust=None, mfa=True, verified=False, source="refresh",
                      stepup: bool | None = None):
        if trust is None:
            trust = self.read(request, "gw_admin", "session").get("trust", False)
        previous = stepup_until(request, self.gw._admin_secret()) if stepup is None else None
        lease = None
        if getattr(request.state, "public_state4_ok", False):
            # admin_change verified the old session and issued the successor in one transaction.
            lease = request.state.refreshed_lease
            if not lease:
                locked_resp = (RedirectResponse("/portal", 302, headers=NO_STORE) if isinstance(resp, RedirectResponse)
                               else success(admin_locked=True, redirect_url="/portal"))
                return clear_admin_cookies(locked_resp, self.gw._is_https_request(request))
            self.set_portal_lease(request, resp, lease)
        await self.gw._issue_admin_cookie(resp, request=request, secure=self.gw._is_https_request(request),
                                          ver=ver, trust_device=trust, mfa=mfa, source=source, existing_lease=lease,
                                          stepup=(verified or bool(previous)) if stepup is None else stepup,
                                          stepup_exp=None if verified else previous)
        if stepup is False:
            resp.delete_cookie("gw_stepup", path="/", secure=self.gw._is_https_request(request), httponly=True)
        return resp

    def require_stepup(self, request):
        available = getattr(request.state, "admin_methods", None)
        if available is None:
            return session_denied(request)
        if available and not stepup_until(request, self.gw._admin_secret()):
            return JSONResponse({"error": "stepup_required", "message": "高危操作需要二次验证（Passkey 或 6 位动态码）",
                                 "methods": available}, status_code=428, headers=NO_STORE)
        return None

    def public_entry(self, request):
        if (ec := getattr(self.gw, "edge_check", None)) and ec.is_public_host(request):
            return False
        return (self.gw._is_admin_entry(request, check_cookie=False) or
                (self.gw._is_portal_login_allowed(request) and
                 self.read(request, "gw_pre2fa", "pre2fa").get("origin") == self.origin(request)))

    async def public_options(self, request: Request):
        if not self.public_entry(request):
            return missing()
        state = await auth_state(db.get_store())
        available = methods(state)
        resp = JSONResponse(dict(has_passkey="passkey" in available, has_totp="totp" in available,
                                 has_discord_admin=bool(state["admin_discord_id"]), two_fa_enabled=bool(available),
                                 discord_login_url="/auth/discord/admin-login",
                                 **self.metadata(request, state, db.get_store().list_admin_passkeys())), headers=NO_STORE)
        ctx = (request.cookies.get("zy_admin_oauth_ctx") or "").strip()
        if not (16 <= len(ctx) <= 128 and ctx.isascii()):
            cookie(resp, "zy_admin_oauth_ctx", secrets.token_urlsafe(24), 86400 * 30, self.gw._is_https_request(request))
        return resp

    async def config(self, request: Request):
        if deny := self.gw._require_admin_api(request):
            return deny
        store = db.get_store()
        state = await auth_state(store, request)
        keys = store.list_admin_passkeys()
        from .identity import member_token
        admin_ref = f"@{state['admin_discord_username']}" if state["admin_discord_username"] else (member_token(state["admin_discord_id"]) if state["admin_discord_id"] else "")
        return JSONResponse(dict(
            admin_host=self.domains(request)[1] or self.gw.GATEWAY_ADMIN_HOST or self.gw._host_of(request),
            has_custom_password=bool(state["admin_password_hash"]), **self.portal_location(request),
            admin_discord_id=admin_ref,
            admin_discord_username=state["admin_discord_username"], totp_enabled="totp" in methods(state),
            passkeys=keys, two_fa_active=bool(methods(state)), **self.metadata(request, state, keys),
            stepup_valid_until=stepup_until(request, self.gw._admin_secret()),
            trusted_sessions_ver=int(state["admin_sessions_ver"])), headers=NO_STORE)

    async def delete_key(self, request: Request, cred_id: str):
        if deny := self.gw._require_admin_api(request) or self.require_stepup(request):
            return deny
        store = db.get_store()
        try:
            ver = await change(store, request.state.admin_lease["admin_ver"], remove_key=cred_id, bump=True,
                               refresh_request=request)
        except ValueError:
            return failure("Passkey 不存在", 404)
        return await self.refresh(request, success(), ver)

    async def post(self, request: Request):
        route = request.scope["route"].path.removeprefix(PREFIX + "/")
        route = route.replace("passkey/stepup/", "stepup/passkey/")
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
        state = await auth_state(store, request)
        ver = int(state["admin_sessions_ver"])
        if not public and request.state.admin_lease["admin_ver"] != ver:
            return locked()
        if route.startswith("passkey/register/") and not stepup_until(request, gw._admin_secret()):
            return JSONResponse({"error": "stepup_required", "methods": methods(state)}, status_code=428, headers=NO_STORE)
        if not public and not route.startswith("stepup/") and route != "revoke-sessions":
            if deny := self.require_stepup(request):
                return deny
        try:
            if "passkey/" in route or route in ("2fa/totp", "stepup/totp", "totp/enable"):
                resp = await self.factor(request, route, body, store, state, ver)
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
            ver = await change(store, ver, {"admin_password_hash": digest}, bump=True, refresh_request=request)
            return await self.refresh(request, success(), ver, mfa=bool(methods(state)))
        if route == "discord":
            from .identity import resolve
            try:
                target_raw = body.get("target") or body.get("member_ref") or body.get("admin_discord_id") or body.get("public_code") or ""
                # An explicit empty binding unlinks Discord. Missing fields are invalid.
                unlink = any(body.get(k) == "" for k in ("target", "member_ref", "admin_discord_id", "public_code"))
                did = "" if unlink and not target_raw else resolve(store, target_raw)
            except ValueError as exc:
                return failure(str(exc), 400)
            if did and not re.fullmatch(r"[1-9][0-9]{0,19}", did):
                return failure("Discord ID 格式错误", 400)
            name = str(body.get("admin_discord_username") or "").strip()[:128] if did else ""
            if did and not name:
                u = store.get_discord_user(did)
                if u:
                    name = u.get("username") or ""
            ver = await change(store, ver, {"admin_discord_id": did, "admin_discord_username": name},
                               refresh_request=request)
            return await self.refresh(request, success(), ver, mfa=bool(methods(state)))
        if route == "totp/setup":
            setup = totp_setup()
            enc = token_crypto.encrypt_secret(setup["secret"], aad=TOTP_AAD)
            await change(store, ver, {"admin_totp_pending_enc": enc})
            return JSONResponse(setup, headers=NO_STORE)
        if route == "totp/disable":
            ver = await change(store, ver, {"admin_totp_secret_enc": "", "admin_totp_pending_enc": ""},
                               bump=True, refresh_request=request)
            return await self.refresh(request, success(), ver, mfa=bool(methods(state)))
        if route == "revoke-sessions":
            ver = await change(store, ver, bump=True, refresh_request=request)
            # Revocation alone is never proof of another factor.
            return await self.refresh(request, success(trusted_sessions_ver=ver), ver,
                                      mfa=bool(methods(state)), stepup=False)
        return missing()

    @staticmethod
    def valid_rp(origin, public, admin_origin, purpose, scope):
        if origin == public and public != admin_origin:
            return purpose in ("wa_portal", "wa_stepup", "wa_reg") and scope == "parent"
        if purpose == "wa_portal":
            return origin == public and scope == "parent"
        return (origin == admin_origin and scope in ("parent", "admin_host")
                and (purpose != "wa_reg" or scope == "parent"))

    def passkey_options(self, request, body, store, ver, purpose, binding):
        parent, admin, public, admin_origin = self.domains(request)
        portal = purpose == "wa_portal"
        register = purpose == "wa_reg"
        origin = self.origin(request)
        parent_keys, legacy = self.key_groups(request, store.list_admin_passkeys())
        default_parent = register or portal or parent_keys or origin != admin_origin
        scope = body.get("rp_scope", "parent" if default_parent else "admin_host")
        if not parent or not self.valid_rp(origin, public, admin_origin, purpose, scope):
            return failure("无效的 RP 范围或来源", 400)
        keys = parent_keys if scope == "parent" else legacy
        fields = dict(ver=ver, chal=secrets.token_urlsafe(32), origin=origin, admin_host=admin,
                      rp_id=parent if scope == "parent" else admin, rp_scope=scope, admin_tok_hash=binding)
        attachment = body.get("attachment") or ("platform" if register else "")
        if attachment not in ("", "platform", "cross-platform"):
            return failure("无效的验证器类型", 400)
        if register:
            fields.update(attachment=attachment, name=str(body.get("name") or "Passkey").strip()[:80] or "Passkey")
        else:
            if attachment:
                keys = [k for k in keys if k["attachment"] == attachment]
                fields["filter_attachment"] = attachment
            if not keys:
                return failure("尚未注册匹配的 Passkey", 400)
        platform = attachment == "platform" if register else all(k["attachment"] == "platform" for k in keys)
        fields["uv"] = "required" if platform else "preferred"
        ticket = sign(self.gw._admin_secret(), purpose, int(time.time()) + 300, **fields)
        resp = JSONResponse(dict(options(keys, fields, register), challenge_ticket=ticket, rp_scope=scope,
                                 has_legacy_fallback=bool(legacy and scope == "parent" and not portal
                                                          and not register and origin == admin_origin)),
                            headers=NO_STORE)
        cookie(resp, "gw_wa_chal", ticket, 300, self.gw._is_https_request(request))
        return resp

    def challenge(self, request, body, ver, purpose, binding):
        raw = body.get("challenge_ticket", request.cookies.get("gw_wa_chal", ""))
        ticket = read_token(self.gw._admin_secret(), raw, purpose)
        parent, admin, public, admin_origin = self.domains(request)
        scope = ticket.get("rp_scope")
        if (not parent or not self.valid_rp(self.origin(request), public, admin_origin, purpose, scope)
                or ticket["origin"] != self.origin(request)
                or ticket["admin_host"] != admin or ticket["rp_id"] != (parent if scope == "parent" else admin)
                or ticket["ver"] != ver or ticket["admin_tok_hash"] != binding):
            raise ValueError("invalid challenge")
        return ticket

    async def factor(self, request, route, body, store, state, ver):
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
            binding = token_hash(session) if register or stepup else ""
            if route.endswith("/options"):
                return self.passkey_options(request, body, store, ver, purpose, binding)
            ticket = self.challenge(request, body, ver, purpose, binding)
            if register:
                key = registration(body["credential"], ticket)
                ver = await change(store, ver, add_key=key, bump=True, ticket=ticket, refresh_request=request)
                result["passkey"] = next(k for k in store.list_admin_passkeys() if k["id"] == key["id"])
            else:
                await change(store, ver, ticket=ticket, pre_ticket=pre if not stepup else None,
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
            ver = await change(store, ver, changes, otp=(field, encrypted, step), bump=enable,
                               refresh_request=request if enable else None,
                               ticket=pre if route == "2fa/totp" else None)
        if stepup:
            exp = int(time.time()) + 600
            resp = success(stepup_valid_until=exp)
            issue_stepup(resp, self.gw._admin_secret(), session, secure, exp)
            return resp
        trust = None if register or route == "totp/enable" else body.get("trust_device", pre.get("trust")) is True
        return await self.refresh(request, success(**result), ver, trust=trust, verified=True, source=route)


    async def discord_start(self, request: Request, trust_device: bool = False):
        if not self.public_entry(request):
            return missing()
        return await self.start_oauth(request, "admin_login", trust_device)

    async def discord_bind(self, request: Request):
        if deny := self.gw._require_admin_api(request) or self.require_stepup(request):
            if "text/html" in (request.headers.get("accept") or "").lower():
                if deny.status_code == 428:
                    target = "/admin/zy" if getattr(request.state, "public_state4_ok", False) else "/admin"
                    return RedirectResponse(target + "?tab=admin-security&error=" + quote("请先完成二次验证后再绑定 Discord"),
                                            302, headers=NO_STORE)
                if deny.status_code == 401:
                    return self.oauth_error(request, "登录已过期，请重新登录")
            return deny
        return await self.start_oauth(request, "admin_bind", False)

    def oauth_error(self, request, message):
        if (ec := getattr(self.gw, "edge_check", None)) and ec.is_public_host(request):
            target = ("/admin/zy?tab=admin-security&error=" + quote(message)
                      if self.gw._admin_cookie_ok(request) else "/portal")
            return RedirectResponse(target, 302, headers=NO_STORE)
        return RedirectResponse("/login?error=" + quote(message), 302, headers=NO_STORE)

    def callback_url(self, request):
        if getattr(request.state, "public_state4_ok", False):
            return self.domains(request)[2] + "/auth/discord/callback"
        local = self.gw._host_of(request) in ("127.0.0.1", "localhost", "::1")
        return self.origin(request) + ("/auth/discord/callback" if local else "/auth/discord/admin-callback")

    async def start_oauth(self, request, mode, trust):
        store = db.get_store()
        state = await auth_state(store, request)
        cid = store.get_setting("discord_client_id")
        if not cid or not store.get_setting("discord_client_secret"):
            return self.oauth_error(request, "尚未配置 Discord OAuth2")
        if mode == "admin_login" and not state["admin_discord_id"]:
            return self.oauth_error(request, "尚未绑定管理员 Discord 账号")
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
        public = getattr(request.state, "public_state4_ok", False)
        if public and ticket.get("mode") != "admin_bind":
            return missing()
        uri = self.callback_url(request)
        cookie_ok = hmac.compare_digest(ticket.get("binding", ""), token_hash(request.cookies.get(name, ""))) or (
            bool(ticket.get("ctx_hash"))
            and hmac.compare_digest(ticket["ctx_hash"], token_hash(request.cookies.get("zy_admin_oauth_ctx", "")))
        )
        if (error or not code.strip() or ticket.get("redirect_uri") != uri
                or self.origin(request) + request.url.path != uri
                or not cookie_ok):
            return self.oauth_error(request, "授权已失效")
        binding = ticket["mode"] == "admin_bind"
        if binding:
            if deny := gw._require_admin_api(request):
                if "text/html" in (request.headers.get("accept") or "").lower() and deny.status_code == 401:
                    return self.oauth_error(request, "登录已过期，请重新登录")
                return deny
            if ticket["admin_tok_hash"] != token_hash(request.cookies.get("gw_admin", "")):
                return self.oauth_error(request, "会话已变更")
        store = db.get_store()
        if gw._client is None:
            return self.oauth_error(request, "网关尚未就绪")
        try:
            await change(store, ticket["ver"], ticket=ticket)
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
            current = await auth_state(store, request)
            if int(current["admin_sessions_ver"]) != ticket["ver"]:
                raise ValueError()
            if binding:
                ver = await change(store, ticket["ver"], {"admin_discord_id": did,
                    "admin_discord_username": str(user.get("username") or "")[:128]}, refresh_request=request)
                target = "/admin/zy" if public else "/admin"
                resp = RedirectResponse(target + "?tab=admin-security&discord_bound=1", 302, headers=NO_STORE)
                resp = await self.refresh(request, resp, ver, mfa=bool(methods(current)))
            elif hmac.compare_digest(did.encode(), current["admin_discord_id"].encode()):
                resp = await self.first_factor(request, current, "discord", ticket["trust"])
            else:
                logging.getLogger(__name__).warning("Admin Discord identity mismatch from %s", gw._client_ip(request))
                resp = self.oauth_error(request, "非授权管理员Discord账号")
        except (ValueError, AttributeError, TypeError, KeyError, httpx.HTTPError):
            resp = self.oauth_error(request, "Discord 授权验证失败")
        except AuthDenied:
            if not public:
                raise
            resp = RedirectResponse("/portal", 302, headers=NO_STORE)
        resp.delete_cookie(name, secure=gw._is_https_request(request), httponly=True)
        return resp
