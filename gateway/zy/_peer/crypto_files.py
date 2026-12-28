"""Peer credentials, message authentication and safe replica file access."""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import re
import secrets
import socket
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

_NODE = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_MAX_FILE = 16 * 1024 * 1024


@dataclass(frozen=True)
class PeerConfig:
    node_id: str
    role: str
    url: str
    secret: str = field(repr=False)
    interval: float = 15

    @classmethod
    def from_env(cls):
        env = os.environ
        interval = float(env.get("GATEWAY_PEER_SYNC_INTERVAL") or 15) if (
            env.get("GATEWAY_PEER_URL", "").strip() and env.get("GATEWAY_PEER_SECRET", "").strip()
        ) else 15
        return cls(env.get("GATEWAY_NODE_ID", "").strip() or socket.gethostname(),
                   env.get("GATEWAY_PEER_ROLE", "").strip().lower() or "primary",
                   env.get("GATEWAY_PEER_URL", "").strip().rstrip("/"),
                   env.get("GATEWAY_PEER_SECRET", "").strip(), max(3, interval))

    @property
    def enabled(self):
        return bool(self.url and self.secret)

    def __post_init__(self):
        if not self.enabled:
            return
        from .. import peer_sync

        u = urlsplit(self.url)
        if (u.scheme != "https" or not u.hostname or u.username is not None or u.path
                or u.query or u.fragment or not peer_sync._NODE.fullmatch(self.node_id)
                or self.role not in {"primary", "secondary"} or len(self.secret) < 16
                or not math.isfinite(self.interval)):
            raise ValueError("Invalid peer configuration (HTTPS origin, node ID, role or secret)")


def _signature(secret, method, path, ts, nonce, body):
    canonical = f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"
    return hmac.digest(secret.encode(), canonical.encode(), "sha256").hex()


def signed_headers(config: PeerConfig, path: str, *, method="GET", body=b"", now=None, nonce=None):
    from .. import peer_sync

    ts = str(time.time() if now is None else now)
    nonce = nonce or secrets.token_hex(20)
    return {"X-Egg-Peer-Node": config.node_id, "X-Egg-Peer-Ts": ts, "X-Egg-Peer-Nonce": nonce,
            "X-Egg-Peer-Sig": peer_sync._signature(config.secret, method, path, ts, nonce, body)}


def _response_mac(config, nonce, node, body):
    return hmac.digest(config.secret.encode(), f"response\n{nonce}\n{node}\n".encode() + body, "sha256").hex()


def safe_file(root: Path, name: str, *, deleting: bool = False) -> Path:
    if not isinstance(name, str) or not re.fullmatch(
        r"aistudio/accounts/[^/\\:]+\.json|aistudio/accounts/[a-zA-Z0-9_.-]+/(?:auth|meta)\.json|aistudio/config\.yaml|mihomo/profiles/[^/\\:]+|mihomo/profiles\.json", name
    ):
        raise ValueError("Invalid peer path")
    path = root
    for part in name.split("/"):
        path = path / part
        if (part.startswith(".") or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                or not part.isprintable() or path.is_symlink() or getattr(path, "is_junction", lambda: False)()):
            raise ValueError("Unsafe peer path")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Unsafe peer path")
    return path


def _read_file(root, name):
    from .. import peer_sync

    path = peer_sync.safe_file(root, name)
    if not path.is_file() or path.stat().st_size > peer_sync._MAX_FILE:
        raise ValueError("Missing or oversized peer file")
    with path.open("rb") as f:
        meta = os.fstat(f.fileno())
        data = f.read(peer_sync._MAX_FILE + 1)
    if len(data) != meta.st_size or meta.st_nlink != 1:
        raise ValueError("Unstable peer file")
    return data, {"path": name, "mtime": meta.st_mtime, "size": len(data),
                  "sha256": hashlib.sha256(data).hexdigest()}


def _manifest(root):
    from .. import peer_sync

    result = {}
    for pattern in ("aistudio/accounts/*.json", "aistudio/accounts/*/*.json",
                    "aistudio/config.yaml", "mihomo/profiles/*", "mihomo/profiles.json"):
        for path in root.glob(pattern):
            name = path.relative_to(root).as_posix()
            try:
                result[name] = peer_sync._read_file(root, name)[1]
            except (OSError, ValueError):
                continue
    return result


def _account_path(name):
    return name == "aistudio/accounts" or name.startswith("aistudio/accounts/")


def _write_file(root, entry, data):
    from .. import peer_sync

    if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("Peer file integrity error")
    path = peer_sync.safe_file(root, entry["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    if not peer_sync._account_path(entry["path"]) and path.exists() and path.stat().st_mtime >= entry["mtime"]:
        return False
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".peer-", delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            temp.chmod(0o600)
            os.utime(temp, (entry["mtime"], entry["mtime"]))
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return True
