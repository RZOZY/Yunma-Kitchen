"""Administrator credentials, WebAuthn ceremonies and signed cookie helpers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from functools import lru_cache
from urllib.parse import quote

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi.responses import JSONResponse, RedirectResponse

from .. import discord_auth, token_crypto

USER_ID = b"egg-admin-1"
NO_STORE = {"Cache-Control": "no-store"}
HARDWARE = ("usb", "nfc", "ble", "smart-card")
ADMIN_STEPUP_SECONDS = 1800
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


def methods(state):
    return (["totp"] if state.get("admin_totp_secret_enc", "").strip() else []) + (
        ["passkey"] if state["has_passkey"] == "1" else [])


def cookie(resp, name, value, ttl, secure):
    resp.set_cookie(name, value, max_age=ttl, secure=secure, httponly=True, samesite="lax", path="/")


def issue_stepup(resp, secret, token, secure, exp=None):
    now = int(time.time())
    if exp is None:
        exp = now + ADMIN_STEPUP_SECONDS
    cookie(resp, "gw_stepup", sign(secret, "stepup", exp, admin_tok_hash=token_hash(token)),
           max(1, exp - now), secure)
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


def unavailable():
    return JSONResponse({"ok": False, "code": "cluster_auth_unavailable", "message": "管理认证主站暂不可用"},
                        status_code=503, headers=NO_STORE)


def locked():
    return JSONResponse({"success": False, "code": "admin_locked", "message": "管理会话已锁定，请重新验证"},
                        status_code=401, headers=NO_STORE)


def session_denied(request, *, html=False):
    if getattr(request.state, "auth_unavailable", False):
        return unavailable()
    if html:
        url = "/login?locked=1" if request.cookies.get("gw_admin") else "/login"
        return RedirectResponse(url, 302, headers=NO_STORE)
    return locked()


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
