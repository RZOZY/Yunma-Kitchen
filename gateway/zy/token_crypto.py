"""Zero-dependency authenticated encryption & master secret management for Yunma-Kitchen.

Uses RFC 5869 HKDF-SHA256 key derivation + SHA256-CTR stream cipher + Encrypt-then-HMAC-SHA256
(IND-CPA & INT-CTXT authenticated encryption) using only Python's standard library so native
Linux (Altare), Docker, and Windows deployments require zero C/Rust crypto wheels.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import struct
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WRITE_VERSION = "v2"
_TOKEN_SALTS = {
    "v2": b"yunma-kitchen-oauth-token-vault-v2",
    # Existing OAuth and TOTP envelopes must retain the original HKDF salt.
    "v1": b"egg-relay-zy-oauth-token-vault-v1",
}
_NONCE_LEN = 16
_TAG_LEN = 32


def _data_dir() -> Path:
    raw = (os.getenv("EGG_DATA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return _REPO_ROOT / "data"


def get_portal_secret() -> bytes:
    """Load or atomically initialize the 256-bit gateway master secret."""
    env_sec = (os.getenv("GATEWAY_PORTAL_SECRET") or "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    sec_file = _data_dir() / "gateway" / ".portal_secret"
    if sec_file.is_file():
        val = sec_file.read_text(encoding="utf-8").strip()
        if val:
            return val.encode("utf-8")
    sec_file.parent.mkdir(parents=True, exist_ok=True)
    new_sec = secrets.token_hex(32)
    tmp_file = sec_file.with_suffix(".portal_secret.tmp")
    tmp_file.write_text(new_sec, encoding="utf-8")
    tmp_file.replace(sec_file)
    return new_sec.encode("utf-8")


def hkdf_sha256(ikm: bytes, *, salt: bytes, info: bytes, length: int = 64) -> bytes:
    """RFC 5869 HKDF-SHA256 extract-and-expand."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out = bytearray()
    t = b""
    counter = 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([counter]), hashlib.sha256).digest()
        out.extend(t)
        counter += 1
    return bytes(out[:length])


def _derive_aead_keys(master: bytes | None, *, version: str) -> tuple[bytes, bytes]:
    ikm = master if master is not None else get_portal_secret()
    km = hkdf_sha256(
        ikm,
        salt=_TOKEN_SALTS[version],
        info=b"enc+mac-keys",
        length=64,
    )
    return km[:32], km[32:64]


def _keystream_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    offset = 0
    block_idx = 0
    while offset < len(data):
        block = hmac.new(
            enc_key,
            nonce + struct.pack(">Q", block_idx),
            hashlib.sha256,
        ).digest()
        chunk = data[offset : offset + 32]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += 32
        block_idx += 1
    return bytes(out)


def _token_tag(mac_key: bytes, version: str, aad: str, nonce: bytes, ciphertext: bytes) -> bytes:
    aad_bytes = aad.encode("utf-8")
    mac_input = (
        version.encode("ascii") + b"|"
        + struct.pack(">I", len(aad_bytes))
        + aad_bytes
        + nonce
        + ciphertext
    )
    return hmac.new(mac_key, mac_input, hashlib.sha256).digest()


def encrypt_secret(plaintext: str, *, aad: str = "", master: bytes | None = None) -> str:
    """Encrypt a sensitive token string into a compact URL-safe AEAD envelope (`v2:...`)."""
    if not plaintext:
        return ""
    enc_key, mac_key = _derive_aead_keys(master, version=_WRITE_VERSION)
    nonce = secrets.token_bytes(_NONCE_LEN)
    pt_bytes = plaintext.encode("utf-8")
    ct_bytes = _keystream_xor(enc_key, nonce, pt_bytes)
    tag = _token_tag(mac_key, _WRITE_VERSION, aad, nonce, ct_bytes)
    blob = base64.urlsafe_b64encode(nonce + ct_bytes + tag).decode("ascii").rstrip("=")
    return f"{_WRITE_VERSION}:{blob}"


def decrypt_secret(envelope: str | None, *, aad: str = "", master: bytes | None = None) -> str | None:
    """Authenticate and decrypt v2 or legacy v1 envelopes, returning None on mismatch."""
    version, _, b64 = (envelope or "").strip().partition(":")
    if version not in _TOKEN_SALTS or not b64:
        return None
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode(b64 + pad)
    except Exception:
        return None
    if len(decoded) < _NONCE_LEN + _TAG_LEN:
        return None
    nonce = decoded[:_NONCE_LEN]
    tag = decoded[-_TAG_LEN:]
    ct_bytes = decoded[_NONCE_LEN:-_TAG_LEN]
    enc_key, mac_key = _derive_aead_keys(master, version=version)
    expected_tag = _token_tag(mac_key, version, aad, nonce, ct_bytes)
    if not hmac.compare_digest(tag, expected_tag):
        return None
    try:
        return _keystream_xor(enc_key, nonce, ct_bytes).decode("utf-8")
    except UnicodeDecodeError:
        return None
