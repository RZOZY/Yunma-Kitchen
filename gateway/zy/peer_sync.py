"""Authenticated two-node pull replication. No network I/O inside a SQLite transaction."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, suppress
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from ._db.layout_prefs import layout_subject, save_subject, valid_panel, valid_subject
from .lease_rpc import LeaseRPC

_NODE = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_LOCAL_SETTINGS = ("tunnel_mode", "tunnel_token")
_TABLES = {
    "system_settings": ("key",),
    "admin_passkeys": ("id",),
    "admin_auth_nonces": ("nonce",),
    "admin_unlock_leases": ("lease_id",),
    "quota_tiers": ("id",),
    "model_buckets": ("id",),
    "user_standing_ledger": ("discord_id",),
    "discord_users": ("discord_id",),
    "api_keys": ("key_id",),
    "lottery_windows": ("pt_date", "window_idx"),
    "lottery_applications": ("pt_date", "window_idx", "discord_id"),
    "quota_grants": ("pt_date", "window_idx", "discord_id", "bucket_id"),
    "quota_grant_leases": ("lease_id",),
    "penalty_events": ("uid",),
    "penalty_appeals": ("uid",),
    "discord_pre_blacklist": ("entry_uid",),
    "ui_layout_subjects": ("subject_key", "surface"),
    "ui_layout_prefs": ("subject_key", "surface", "page_id", "panel_id"),
}
_PURGE_CLOCKS = {
    "discord_users": ("created_at",), "api_keys": ("created_at",),
    "user_standing_ledger": ("updated_at",), "penalty_events": ("created_at",),
    "penalty_appeals": ("created_at", "resolved_at"),
}
_CLOCKS = {"user_standing_ledger": "updated_at", "lottery_windows": "MAX(created_at,settled_at)", "penalty_events": "created_at",
           "penalty_appeals": "MAX(created_at,resolved_at)",
           "peer_tombstones": "deleted_at"}
_COUNTERS = {
    "daily_usage": ("daily_usage", ("subject_id", "pt_date", "bucket_id"), "success_count", "error_count"),
    "quota_grant": ("quota_grants", _TABLES["quota_grants"], "used_valid", "junk_strikes"),
    "api_key_used": ("api_keys", ("key_id",), "total_used", None),
}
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
        u = urlsplit(self.url)
        if (u.scheme != "https" or not u.hostname or u.username is not None or u.path
                or u.query or u.fragment or not _NODE.fullmatch(self.node_id)
                or self.role not in {"primary", "secondary"} or len(self.secret) < 16
                or not math.isfinite(self.interval)):
            raise ValueError("Invalid peer configuration (HTTPS origin, node ID, role or secret)")


def _signature(secret, method, path, ts, nonce, body):
    canonical = f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"
    return hmac.digest(secret.encode(), canonical.encode(), "sha256").hex()


def signed_headers(config: PeerConfig, path: str, *, method="GET", body=b"", now=None, nonce=None):
    ts = str(time.time() if now is None else now)
    nonce = nonce or secrets.token_hex(20)
    return {"X-Egg-Peer-Node": config.node_id, "X-Egg-Peer-Ts": ts, "X-Egg-Peer-Nonce": nonce,
            "X-Egg-Peer-Sig": _signature(config.secret, method, path, ts, nonce, body)}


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
    path = safe_file(root, name)
    if not path.is_file() or path.stat().st_size > _MAX_FILE:
        raise ValueError("Missing or oversized peer file")
    with path.open("rb") as f:
        meta = os.fstat(f.fileno())
        data = f.read(_MAX_FILE + 1)
    if len(data) != meta.st_size or meta.st_nlink != 1:
        raise ValueError("Unstable peer file")
    return data, {"path": name, "mtime": meta.st_mtime, "size": len(data),
                  "sha256": hashlib.sha256(data).hexdigest()}


def _manifest(root):
    result = {}
    for pattern in ("aistudio/accounts/*.json", "aistudio/accounts/*/*.json",
                    "aistudio/config.yaml", "mihomo/profiles/*", "mihomo/profiles.json"):
        for path in root.glob(pattern):
            name = path.relative_to(root).as_posix()
            try:
                result[name] = _read_file(root, name)[1]
            except (OSError, ValueError):
                continue
    return result


def _account_path(name):
    return name == "aistudio/accounts" or name.startswith("aistudio/accounts/")


def _write_file(root, entry, data):
    if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("Peer file integrity error")
    path = safe_file(root, entry["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    if not _account_path(entry["path"]) and path.exists() and path.stat().st_mtime >= entry["mtime"]:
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


def _where(keys):
    return " AND ".join(k + "=?" for k in keys)


def _key(row, keys):
    return "|".join(str(row[k]) for k in keys)


def _valid_layout_row(table, row):
    surface, node, ts = row["surface"], row["origin_node"], row["updated_at"]
    if (not valid_subject(row["subject_key"], surface)
            or not isinstance(node, str) or (node and not _NODE.fullmatch(node))
            or type(ts) not in (int, float) or not 0 <= ts < 2**53):
        return False
    for name, minimum in (("subject_gen", 1), ("reset_epoch", 0)):
        if type(row[name]) is not int or not minimum <= row[name] < 2**53:
            return False
    if table == "ui_layout_subjects":
        return (type(row["purged"]) is int and row["purged"] in (0, 1)
                and (not row["purged"] or (surface == "portal" and row["reset_epoch"] == 0)))
    rev = row["revision"]
    return (type(rev) is int and 1 <= rev < 2**53
            and (rev != 1 or (row["subject_gen"] == 1 and row["reset_epoch"] == 0))
            and valid_panel(surface, row, seed=rev == 1))


def _subject_rank(row):
    return (row["subject_gen"], row["purged"], 0 if row["purged"] else row["reset_epoch"],
            row["updated_at"], row["origin_node"])


def _layout_rank(row):
    # Imports sort by earliest time. Explicit writes always outrank imports.
    stamp = -row["updated_at"] if row["revision"] == 1 else row["updated_at"]
    return (row["subject_gen"], row["reset_epoch"], row["revision"], stamp, row["origin_node"], row["pin_mode"])


def _accept_layout_version(conn, row):
    key, surface = row["subject_key"], row["surface"]
    subject = layout_subject(conn, key, surface) or {}
    barrier = subject.get("subject_gen", 1), subject.get("reset_epoch", 0)
    version = row["subject_gen"], row["reset_epoch"]
    if version < barrier or (subject.get("purged") and version[0] <= barrier[0]):
        return False
    if version > barrier:
        # A delta can carry a panel without the subject that advanced its barrier.
        save_subject(conn, key, surface, version[0], 0, version[1], row["origin_node"], row["updated_at"])
    return True


def _grant_status_rank(status):
    if status.startswith("revoked_"):
        return 5
    if status in ("returned", "released"):
        return 4
    return {"active": 0, "exhausted": 1, "expired": 2}.get(status, 3)


def _seed(conn, node):
    # Convert manual subjects once; local AUTOINCREMENT values have no peer meaning.
    conn.execute("""UPDATE daily_usage SET subject_id='key:'||(
        SELECT key_id FROM api_keys WHERE subject_id='key:'||api_keys.id)
        WHERE EXISTS(SELECT 1 FROM api_keys WHERE subject_id='key:'||api_keys.id)""")
    for kind, (table, keys, a, b) in _COUNTERS.items():
        natural = "||'|'||".join("t." + k for k in keys)
        conn.execute(f"""INSERT INTO peer_usage_shards
            SELECT ?, ?, {natural}, SUM({a}), SUM({b or '0'}), MAX(t.updated_at)
            FROM {table} t WHERE NOT EXISTS (
                SELECT 1 FROM peer_usage_shards WHERE shard_kind=? AND natural_key={natural})
            GROUP BY {natural}""", (node, kind, kind))


def _materialize(conn, kind, natural):
    table, keys, a, b = _COUNTERS[kind]
    values = natural.split("|")
    if len(values) != len(keys):
        raise ValueError("Bad counter key")
    if kind == "quota_grant":
        # Subtract two-ticket costs per origin, leaving legacy usage at one call per ticket.
        used, calls, junk = conn.execute("""
            SELECT COALESCE(SUM(u.count_a),0),
                   COALESCE(SUM(MAX(0, u.count_a - COALESCE(c.v24_cost,0)) + COALESCE(c.v24_calls,0)),0),
                   COALESCE(SUM(u.count_b),0)
            FROM peer_usage_shards u LEFT JOIN peer_grant_call_shards c
              ON c.origin_node=u.origin_node AND c.natural_key=u.natural_key
            WHERE u.shard_kind='quota_grant' AND u.natural_key=?""", (natural,)).fetchone()
        # A grant can be frozen before its first successful call.
        locked = conn.execute("""SELECT COALESCE(SUM(cost),0) FROM quota_grant_leases
            WHERE natural_key=? AND state='orphaned_locked'""", (natural,)).fetchone()[0]
        # A late debit or lock can reduce a refund, never turn a reclaim into one.
        conn.execute(f"""UPDATE quota_grants SET used_valid=?, calls_valid=?, junk_strikes=?,
            orphaned_locked_quota=?,
            returned_quota=MIN(returned_quota,MAX(0,granted_quota-reclaimed_quota-?)),
            returned_eligible=MIN(returned_eligible,returned_quota,MAX(0,granted_quota-reclaimed_quota-?)),
            status=CASE WHEN status='active' AND ?>=MAX(0,granted_quota-returned_quota-reclaimed_quota-?)
                        THEN 'exhausted' ELSE status END
            WHERE {_where(keys)}""", (used, calls, junk, locked, used+locked, used+locked, used, locked, *values))
        return
    x, y, stamp = conn.execute("""SELECT SUM(count_a),SUM(count_b),MAX(updated_at)
        FROM peer_usage_shards WHERE shard_kind=? AND natural_key=?""", (kind, natural)).fetchone()
    if x is None:
        return
    if kind == "daily_usage":
        conn.execute("""INSERT INTO daily_usage VALUES(?,?,?,?,?,?)
            ON CONFLICT(subject_id,pt_date,bucket_id) DO UPDATE SET
            success_count=excluded.success_count,error_count=excluded.error_count,updated_at=excluded.updated_at""",
                     (*values, x, y, stamp))
    else:
        conn.execute("UPDATE api_keys SET total_used=? WHERE key_id=?", (x, natural))


class PeerSync(LeaseRPC):
    def __init__(self, store, root: Path, config: PeerConfig | None = None):
        self.store, self.root = store, root
        self.config = config or PeerConfig.from_env()
        self.enabled = self.config.enabled
        self._seen = {}
        self._lock = threading.Lock()
        self._pull_lock = asyncio.Lock()
        self._action_lock = asyncio.Lock()
        self._action_tasks: set[asyncio.Task] = set()
        self.last_mihomo_error = ""
        self._task = None
        self._last_fast = -math.inf
        self._since = 0.0
        self.client = None
        self.on_files = None
        self.last_pull_ok_at = 0.0
        self.last_pull_error = ""
        self.last_peer_node_id = ""
        self.remote_telemetry = {}
        self.local_services = {}
        self.pull_count = 0
        self.tunnel_state = "active"
        self.primary_failures = 0
        self._standby_grace_until = 0.0
        self._last_primary = ""
        self._next_check = 0.0
        self._primary_ready = False
        self._notify_task = None
        self._notify_pending = False

    def load_epoch(self):
        super().load_epoch()
        # Warm the host policy once after schema initialization, before requests.
        self.store.public_base_url = self.store.get_setting("public_base_url", "")

    def explicit_auth_primary(self) -> str:
        return (self.store.get_setting("cluster_primary_node", "").strip()
                or os.getenv("GATEWAY_DEFAULT_PRIMARY", "").strip())

    def is_auth_primary(self) -> bool:
        if not self.enabled:
            return True
        if self.is_fenced:
            return False
        explicit = self.explicit_auth_primary()
        return explicit == self.config.node_id if explicit else self.config.role == "primary"

    def designated_primary(self) -> str:
        if not self.enabled:
            return self.config.node_id
        configured = self.explicit_auth_primary()
        if configured:
            return configured
        if self.config.role == "primary":
            return self.config.node_id
        return (self.last_peer_node_id or self.store.latest_vps_metrics(remote=True).get("node_id")
                or self.config.node_id)

    def is_draw_primary(self) -> bool:
        return self.config.node_id == self.designated_primary()

    def can_take_over_draw(self, ts, end_ts):
        return (self.enabled and not self.is_fenced and self.primary_failures >= 3
                and ts >= end_ts + 60 and ts - self.last_pull_ok_at >= 60)

    def _write_tunnel_desired(self, state: str) -> None:
        if state not in {"active", "standby", "failover"}:
            raise ValueError("Invalid tunnel state")
        path = self.root / "pids" / "tunnel.desired"
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_file() and path.read_bytes() == state.encode("ascii"):
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(state.encode("ascii"))
        try:
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def evaluate_tunnel(self, healthy: bool | None = None, *, now=None):
        """Only scheduled failed probes increase the failure counter."""
        now = time.time() if now is None else now
        primary = self.designated_primary()
        local = self.config.node_id
        if primary != self._last_primary:
            self.primary_failures = 0
            self._primary_ready = False
            self._next_check = 0.0
            if self._last_primary == local:
                self._standby_grace_until = now + 6
            elif not self._last_primary and primary != local:
                # A gateway restart during a primary outage must not park the rescue tunnel.
                path = self.root / "pids" / "tunnel.desired"
                if path.is_file() and path.read_bytes().strip() == b"failover":
                    self.tunnel_state = "failover"
                    self.primary_failures = 3
            self._last_primary = primary
        if primary == local:
            self.primary_failures = 0
            self._standby_grace_until = 0
            state = "active"
        else:
            if healthy is True:
                self.primary_failures = 0
                self._primary_ready = True
            elif healthy is False:
                self.primary_failures += 1
                self._primary_ready = False
            if self.primary_failures >= 3:
                state = "failover"
            elif self._standby_grace_until and (now < self._standby_grace_until or not self._primary_ready):
                state = "active"
            elif self.tunnel_state == "failover" and not self._primary_ready:
                state = "failover"
            else:
                state = "standby"
                self._standby_grace_until = 0
        self._write_tunnel_desired(state)
        self.tunnel_state = state

    async def check_primary(self, *, now=None):
        ts = time.time() if now is None else now
        self.evaluate_tunnel(now=ts)
        if self._last_primary == self.config.node_id or ts < self._next_check:
            return
        self._next_check = ts + 10
        target = self._last_primary
        try:
            remote = await self.fetch_remote_telemetry()
            healthy = (remote.get("node_id") == target and remote.get("is_primary", True)
                       and remote.get("tunnel_state", "active") == "active")
        except (ValueError, OSError, httpx.HTTPError, TimeoutError, KeyError, RuntimeError):
            healthy = False
        if target == self.designated_primary():
            self.evaluate_tunnel(healthy, now=ts)

    async def switch_primary(self, target_node_id: str, *, confirm_old_primary_halted: bool = False) -> dict:
        local = self.config.node_id
        if not target_node_id or not _NODE.fullmatch(target_node_id):
            raise ValueError("未知的主站节点")
        known = {local}
        if self.enabled:
            known.update((self.last_peer_node_id, self.designated_primary(),
                          os.getenv("GATEWAY_DEFAULT_PRIMARY", "").strip()))
            if not self.last_peer_node_id:
                # Permit initial configuration before the first successful pull.
                known.add(target_node_id)
            elif target_node_id not in known:
                with closing(self.store._connect()) as conn:
                    known.update(row[0] for row in conn.execute("SELECT DISTINCT node_id FROM vps_metrics_history"))
        if target_node_id not in known:
            raise ValueError("未知的主站节点")
        if target_node_id == local and self.enabled:
            await self.promote(emergency=confirm_old_primary_halted)
        self.evaluate_tunnel()
        self.store.set_settings({"cluster_primary_node": target_node_id})
        self.evaluate_tunnel()
        if self.enabled:
            await self.notify_peer_changed()
            await self.pull(quick=True, before_draw=True)
        return self.status()

    def schedule_notify(self):
        if not self.enabled:
            return
        # Burst traffic needs at most one in-flight pull and one following the last commit.
        self._notify_pending = True
        if self._notify_task is not None and not self._notify_task.done():
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Synchronous workers rely on the route notification or periodic pull.
            return

        async def drain():
            while self._notify_pending:
                self._notify_pending = False
                await self.notify_peer_changed()

        task = self._notify_task = loop.create_task(drain(), name="peer-change")
        self._action_tasks.add(task)
        task.add_done_callback(self._action_tasks.discard)

    async def notify_peer_changed(self):
        if not self.enabled:
            return False
        async def send(client):
            response = await self._get(client, "/__zy/peer/cluster-changed", method="POST")
            return response.json().get("ok") is True
        try:
            async with asyncio.timeout(3):
                if self.client is not None:
                    return await send(self.client)
                async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                    return await send(client)
        except Exception as exc:
            self.last_pull_error = "notify " + type(exc).__name__
            return False

    def status(self):
        primary = self.designated_primary()
        return {"mode": "primary_standby" if self.enabled else "standalone", "primary_node": primary,
                "is_primary": primary == self.config.node_id, "tunnel_state": self.tunnel_state,
                "failover_active": self.tunnel_state == "failover", "primary_failures": self.primary_failures,
                "enabled": self.enabled, "node_id": self.config.node_id, "role": self.config.role,
                "peer_url": self.config.url if self.enabled else "", "last_pull_ok_at": self.last_pull_ok_at,
                "last_pull_error": self.last_pull_error, "last_peer_node_id": self.last_peer_node_id,
                "pull_count": self.pull_count, "last_mihomo_error": self.last_mihomo_error}

    def authenticate(self, headers, path, body, method="GET"):
        if not self.enabled:
            return False
        node, ts, nonce, sig = [headers.get("X-Egg-Peer-" + k, "") for k in ("Node", "Ts", "Nonce", "Sig")]
        now = time.time()
        if (not _NODE.fullmatch(node) or node == self.config.node_id or not _NODE.fullmatch(nonce)
                or not sig.isascii() or len(ts) > 32):
            return False
        try:
            if not abs(now - float(ts)) <= 60:
                return False
        except ValueError:
            return False
        if not hmac.compare_digest(sig, _signature(self.config.secret, method, path, ts, nonce, body)):
            return False
        # The specified canonical input omits the node header. Reserve nonces across all senders.
        with self._lock:
            while self._seen and next(iter(self._seen.values())) <= time.monotonic():
                self._seen.pop(next(iter(self._seen)))
            if nonce in self._seen or len(self._seen) >= 16384:
                return False
            self._seen[nonce] = time.monotonic() + 120
        return True

    def seed(self, conn):
        if self.enabled:
            _seed(conn, self.config.node_id)

    def bump(self, conn, kind, key, now, a=1, b=0):
        if not self.enabled:
            return
        if kind == "quota_grant":
            row = conn.execute("SELECT * FROM quota_grants WHERE id=?", (key,)).fetchone()
            key = _key(row, _TABLES["quota_grants"])
        conn.execute("""INSERT INTO peer_usage_shards VALUES (?,?,?,?,?,?)
            ON CONFLICT(origin_node,shard_kind,natural_key) DO UPDATE SET
            count_a=count_a+excluded.count_a,count_b=count_b+excluded.count_b,updated_at=excluded.updated_at""",
                     (self.config.node_id, kind, key, a, b, now))

    def tombstone(self, conn, kind, key, ts, *, persist=False):
        if self.enabled or persist or kind == "admin_passkey":
            conn.execute("""INSERT INTO peer_tombstones VALUES(?,?,?,?)
                ON CONFLICT(entity_type,entity_key) DO UPDATE SET deleted_at=excluded.deleted_at,
                origin_node=excluded.origin_node WHERE excluded.deleted_at>deleted_at""",
                         (kind, key, ts, self.config.node_id))

    def rotate(self, conn, old, new, ts):
        if self.enabled:
            self.tombstone(conn, "api_key", old, ts)
            conn.execute("""UPDATE peer_usage_shards SET natural_key=?,updated_at=?
                WHERE shard_kind='api_key_used' AND natural_key=?""", (new, ts, old))
            conn.execute("UPDATE daily_usage SET subject_id=? WHERE subject_id=?", ("key:"+new, "key:"+old))
            conn.execute("""UPDATE peer_usage_shards SET natural_key=?||substr(natural_key,?),updated_at=?
                WHERE shard_kind='daily_usage' AND natural_key LIKE ?""",
                         ("key:"+new, len(old)+5, ts, "key:"+old+"|%"))

    def deleted_file(self, name):
        if not self.enabled or (_account_path(name) and not self.is_draw_primary()):
            return
        safe_file(self.root, name, deleting=True)
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            self.tombstone(conn, "file", name, time.time())

    def admin_snapshot(self):
        with closing(self.store._connect()) as conn:
            conn.execute("BEGIN")
            def rows(query):
                return [dict(r) for r in conn.execute(query)]
            return {
                "node_id": self.config.node_id,
                "system_settings": rows("SELECT * FROM system_settings WHERE key GLOB 'admin_*'"),
                "admin_passkeys": rows("SELECT * FROM admin_passkeys"),
                "admin_auth_nonces": rows("SELECT * FROM admin_auth_nonces WHERE expires_at>unixepoch()"),
                "admin_unlock_leases": rows("SELECT * FROM admin_unlock_leases"),
                "peer_tombstones": rows("SELECT * FROM peer_tombstones WHERE entity_type='admin_passkey'"),
            }

    def _admin_auth_operation(self, op, payload):
        if op == "get_state":
            return {"state": self.store.admin_state()}
        if op in ("verify_portal_admin", "create_portal_lease"):
            if op == "verify_portal_admin":
                result = self.store.verify_portal_admin(**payload)
            else:
                lease = self.store.create_portal_admin_lease(**payload)
                result = {"lease": lease} if lease else None
            return result or {"ok": False, "status": 401, "code": "admin_locked"}
        if op == "create_lease":
            return {"lease": self.store.create_admin_unlock_lease(**payload)}
        if op in ("verify_lease", "touch_lease"):
            check = (self.store.verify_admin_unlock_lease if op == "verify_lease"
                     else self.store.touch_admin_unlock_lease)
            lease = check(**payload)
            if lease is None:
                return {"ok": False, "status": 401, "code": "admin_locked"}
            return {"lease": lease}
        if op == "revoke_lease":
            return {"revoked": self.store.revoke_admin_unlock_leases(**payload)}
        if op == "consume_nonce":
            ticket = payload.get("ticket") or payload
            ver = payload.get("admin_ver", payload.get("ver", ticket.get("ver")))
            if ver is None:
                ver = int(self.store.get_setting("admin_sessions_ver", "1"))
            proof = {"nonce": ticket["nonce"], "exp": ticket.get("exp", ticket.get("expires_at"))}
            if not proof["nonce"] or not math.isfinite(proof["exp"]):
                raise ValueError("invalid nonce")
            return {"ver": self.store.admin_change(ver, ticket=proof)}
        if op == "admin_change":
            updates = payload.get("updates") or {}
            if not isinstance(updates, dict) or any(not key.startswith("admin_") for key in updates):
                raise ValueError("invalid admin settings")
            result = self.store.admin_change(**payload)
            return result if isinstance(result, dict) else {"ver": result}
        return {"ok": False, "status": 400, "code": "invalid_auth_op"}

    def _execute_admin_auth(self, op, payload, target=None):
        from ._db.admin_settings import Last2FAProtected

        # Serialize the authority check, operation and response with fence-epoch.
        # The route must never recursively forward a peer's request.
        with self.store._lock:
            if not self.is_auth_primary() or (target is not None and target != self.config.node_id):
                return {"ok": False, "code": "not_auth_primary"}
            try:
                if not isinstance(payload, dict):
                    raise TypeError("invalid payload")
                result = self._admin_auth_operation(op, payload)
            except Last2FAProtected as exc:
                result = {"ok": False, "status": 409, "code": exc.code, "message": str(exc)}
            except ValueError as exc:
                result = {"ok": False, "status": 409, "code": "admin_auth_rejected", "message": str(exc)}
            except (KeyError, TypeError, AttributeError, OverflowError, sqlite3.IntegrityError):
                result = {"ok": False, "status": 400, "code": "invalid_auth_payload"}
            if op == "verify_portal_admin" and target is None:
                return {"ok": True, "status": 200, **result, "write_epoch": self.current_write_epoch}
            return {"ok": True, "status": 200, **result, "write_epoch": self.current_write_epoch,
                    "snapshot": self.admin_snapshot()}

    async def admin_auth_rpc(self, op, payload):
        """Return a primary decision and its HTTP status. Never authorize from a standby cache."""
        unavailable = {"ok": False, "status": 503, "code": "cluster_auth_unavailable"}
        try:
            if self.is_auth_primary():
                result = await asyncio.to_thread(self._execute_admin_auth, op, payload)
                return unavailable if result.get("code") == "not_auth_primary" else result
            target = self.explicit_auth_primary() or self.last_peer_node_id
            if not target or target == self.config.node_id:
                return unavailable
            async with asyncio.timeout(5):
                result = await self._post_peer("admin-auth-rpc", {"target": target, "op": op, "payload": payload})
            if (result.get("code") == "not_auth_primary" or result["snapshot"]["node_id"] != target
                    or type(result["ok"]) is not bool or result["write_epoch"] < self.current_write_epoch
                    or self.is_auth_primary() or target != (self.explicit_auth_primary() or self.last_peer_node_id)):
                return unavailable
            await asyncio.to_thread(self.merge, result["snapshot"])
            return result
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError,
                sqlite3.Error) as exc:
            self.last_pull_error = "admin auth " + type(exc).__name__
            return unavailable

    def snapshot(self, since=0.0, *, metrics_since=None):
        from . import vps_monitor
        result = {"node_id": self.config.node_id, "node_boot_seq": self.node_boot_seq, "ts": time.time(),
                  "telemetry": vps_monitor.local_telemetry(self.store)}
        with closing(self.store._connect()) as conn:
            conn.execute("BEGIN")
            result["vps_metrics_history"] = [dict(row) for row in conn.execute(
                "SELECT * FROM vps_metrics_history WHERE updated_at>?", (since if metrics_since is None else metrics_since,))]
            for table in (*_TABLES, "peer_tombstones", "peer_usage_shards", "peer_grant_call_shards"):
                clock = _CLOCKS.get(table, "updated_at")
                # Explicit changes to a pending schedule need not advance created_at.
                lower = 0 if table == "lottery_windows" else since
                sql = f"SELECT * FROM {table} WHERE {clock}>=?"
                if table == "system_settings":
                    sql += " AND key NOT IN ('tunnel_token','tunnel_mode')"
                result[table] = [dict(row) for row in conn.execute(sql, (lower,))]
        result["files"] = list(_manifest(self.root).values())
        return result

    def _merge_pre_blacklist_locked(self, conn, row, current, gone):
        uid, did = row["entry_uid"], row.get("discord_id")
        if not re.fullmatch(r"[0-9]{15,22}", did or "") or ("pre_blacklist", uid) in gone:
            return
        if current and current["discord_id"] != did:
            # Entry identities are immutable, including across rolling upgrades.
            return
        local = current or conn.execute("""SELECT * FROM discord_pre_blacklist
            WHERE discord_id=? AND discord_id!=''""", (did,)).fetchone()
        merged = row
        if local:
            winner, loser = sorted((local, row), key=lambda v: v["entry_uid"])
            if winner["entry_uid"] != loser["entry_uid"]:
                ts = time.time()
                self.store._remove_pre_blacklist_locked(conn, loser, ts, "merge", winner["entry_uid"])
                gone["pre_blacklist", loser["entry_uid"]] = ts
            latest = max((local, row), key=lambda v: (v["updated_at"], v["last_hit_at"],
                                                       v["username_norm"], v["reason"]))
            merged = dict(latest, entry_uid=winner["entry_uid"])
            for field in ("hit_count", "last_hit_at", "updated_at", "locked_at", "created_at"):
                merged[field] = max(local[field], row[field])
        conn.execute("""INSERT INTO discord_pre_blacklist
            (entry_uid,username_norm,discord_id,reason,hit_count,last_hit_at,locked_at,created_at,updated_at)
            VALUES(:entry_uid,:username_norm,:discord_id,:reason,:hit_count,:last_hit_at,:locked_at,:created_at,:updated_at)
            ON CONFLICT(entry_uid) DO UPDATE SET username_norm=excluded.username_norm,
            reason=excluded.reason,hit_count=excluded.hit_count,
            last_hit_at=excluded.last_hit_at,locked_at=excluded.locked_at,
            created_at=excluded.created_at,updated_at=excluded.updated_at""", merged)

    def _enforce_pre_blacklist_locked(self, conn, snapshot, invalidated):
        # Run after materializing usage so a newly imported grant returns only its unused balance.
        if not conn.execute("SELECT 1 FROM discord_pre_blacklist LIMIT 1").fetchone():
            return
        affected = {r["discord_id"] for table in ("discord_pre_blacklist", "discord_users", "api_keys",
                                                  "lottery_applications", "quota_grants")
                    for r in snapshot.get(table, []) if r.get("discord_id")}
        ts = time.time()
        locked = conn.execute("SELECT discord_id FROM discord_pre_blacklist")
        for did in affected.intersection(r[0] for r in locked):
            self.store._evict_for_pre_blacklist_locked(conn, did, ts, newly_blocked=did not in invalidated)

    def merge(self, snapshot, *, fenced_epoch=None):
        source = snapshot.get("node_id")
        accept_accounts = not self.is_draw_primary() and source == self.designated_primary()
        dirty = set()
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if snapshot.get("vps_metrics_history"):
                self.store.merge_vps_rows(conn, snapshot["vps_metrics_history"])
            for t in snapshot.get("peer_tombstones", []):
                if not accept_accounts and t["entity_type"] == "file" and _account_path(t["entity_key"]):
                    continue
                conn.execute("""INSERT INTO peer_tombstones VALUES(?,?,?,?)
                    ON CONFLICT(entity_type,entity_key) DO UPDATE SET deleted_at=excluded.deleted_at,
                    origin_node=excluded.origin_node WHERE deleted_at<excluded.deleted_at""",
                    (t["entity_type"], t["entity_key"], t["deleted_at"], t["origin_node"]))
            gone = {(t[0], t[1]): t[2] for t in conn.execute("SELECT * FROM peer_tombstones")}
            if any(kind == "member_purge" for kind, _ in gone):
                # A permanent tombstone must not cause a separate scan of each history table per member.
                for table, clocks in _PURGE_CLOCKS.items():
                    cutoff = " AND ".join(f"{table}.{field}<=deleted_at" for field in clocks)
                    conn.execute(f"""DELETE FROM {table} WHERE EXISTS (SELECT 1 FROM peer_tombstones
                        WHERE entity_type='member_purge' AND entity_key={table}.discord_id AND {cutoff})""")
                self.store._release_purged_grants_locked(conn)
            layout_targets = set()
            invalidated = {r[0] for r in conn.execute(
                "SELECT discord_id FROM discord_pre_blacklist WHERE discord_id!=''")}
            conn.execute("""DELETE FROM discord_pre_blacklist WHERE entry_uid IN
                         (SELECT entity_key FROM peer_tombstones WHERE entity_type='pre_blacklist')""")
            conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (time.time(),))
            conn.execute("""DELETE FROM admin_passkeys WHERE id IN
                         (SELECT entity_key FROM peer_tombstones WHERE entity_type='admin_passkey')""")
            conn.execute("""DELETE FROM discord_users WHERE EXISTS (SELECT 1 FROM peer_tombstones
                WHERE entity_type='discord_user' AND entity_key=discord_users.discord_id
                AND deleted_at>=discord_users.created_at)""")
            conn.execute("""DELETE FROM api_keys WHERE EXISTS (SELECT 1 FROM peer_tombstones
                WHERE deleted_at>=api_keys.created_at AND (
                    (entity_type='api_key' AND entity_key=api_keys.key_id) OR
                    (entity_type='discord_user' AND entity_key=api_keys.discord_id)))""")
            conn.execute("""DELETE FROM observed_user_agents WHERE EXISTS (SELECT 1 FROM peer_tombstones
                WHERE entity_type='observed_ua' AND entity_key=observed_user_agents.user_agent AND deleted_at>=observed_user_agents.last_seen)""")
            for table, keys in _TABLES.items():
                # Peers may run different schema versions. Keep local surrogate IDs local.
                table_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if "id" not in keys:
                    table_cols.discard("id")
                incoming_rows = snapshot.get(table, [])
                layout = table in ("ui_layout_subjects", "ui_layout_prefs")
                if layout and not isinstance(incoming_rows, (list, tuple)):
                    continue
                for incoming in incoming_rows:
                    if layout:
                        if isinstance(incoming, sqlite3.Row):
                            incoming = dict(incoming)
                        if (not isinstance(incoming, dict) or not table_cols.issubset(incoming)
                                or not _valid_layout_row(table, incoming)):
                            continue
                    row = {k: v for k, v in incoming.items() if k in table_cols}
                    if table in _PURGE_CLOCKS:
                        purge_ts = gone.get(("member_purge", row.get("discord_id")), -1)
                        if max(row[field] for field in _PURGE_CLOCKS[table]) <= purge_ts:
                            continue
                    if table == "quota_grants":
                        row.setdefault("expires_at", 0.0)
                    values = tuple(row[k] for k in keys)
                    if table in ("model_buckets", "quota_grants", "lottery_applications"):
                        from .buckets import is_retired_ai_studio_model
                        if is_retired_ai_studio_model(row["id" if table == "model_buckets" else "bucket_id"]):
                            if table == "model_buckets":
                                continue
                            if table == "quota_grants" and (row["status"] == "active" or row["audit_status"] == "pending"):
                                row.update(status="expired", audit_status="exempt_retired")
                            elif table == "lottery_applications" and row["status"] == "pending":
                                row["status"] = "cancelled"
                    if table in ("discord_users", "api_keys"):
                        did = row.get("discord_id")
                        if not (did or "").strip() or gone.get(("discord_user", did), -1) >= row["created_at"]:
                            continue
                        if table == "api_keys" and (row["owner_type"] != "discord"
                                or ("api_key", row["key_id"]) in gone):
                            continue
                    if table in ("quota_grants", "lottery_applications"):
                        deleted = max(gone.get((kind, row["discord_id"]), -1)
                                      for kind in ("discord_user", "member_purge"))
                        if table == "quota_grants" and row["status"] == "active" and row["created_at"] <= deleted:
                            continue
                        if table == "lottery_applications" and row["status"] == "pending" and row["updated_at"] <= deleted:
                            continue
                    if table == "system_settings" and values[0] in _LOCAL_SETTINGS:
                        continue
                    if table == "ui_layout_prefs" and not _accept_layout_version(conn, row):
                        continue
                    current = conn.execute(f"SELECT * FROM {table} WHERE {_where(keys)} ORDER BY rowid DESC LIMIT 1",
                                           values).fetchone()
                    if table == "ui_layout_subjects":
                        if not current or _subject_rank(row) > _subject_rank(dict(current)):
                            save_subject(conn, *values, row["subject_gen"], row["purged"], row["reset_epoch"],
                                         row["origin_node"], row["updated_at"])
                        continue
                    if table == "ui_layout_prefs":
                        if current and _layout_rank(row) <= _layout_rank(dict(current)):
                            continue
                        layout_targets.add(values[:2])
                    elif table == "quota_grant_leases":
                        if row["state"] not in ("reserved", "committed", "released", "orphaned_locked"):
                            raise ValueError("Invalid peer lease state")
                        # Only reserved -> terminal is legal, regardless of clock skew.
                        if current and (current["state"] != "reserved" or row["state"] == "reserved"):
                            continue
                        if row["natural_key"] and (not current or row["state"] == "orphaned_locked"):
                            dirty.add(("quota_grant", row["natural_key"]))
                    elif table == "quota_grants":
                        if current:
                            inc_gen = int(row.get("grant_gen") or 1)
                            cur_gen = int(current["grant_gen"] or 1)
                            if inc_gen < cur_gen:
                                continue
                            if inc_gen == cur_gen:
                                # Reclaim and terminal lease replay can share one clock tick.
                                if (_grant_status_rank(row["status"]), row["updated_at"],
                                        row["audit_status"] != "pending", row.get("reclaimed_quota", 0)) <= (
                                        _grant_status_rank(current["status"]), current["updated_at"],
                                        current["audit_status"] != "pending", current["reclaimed_quota"]):
                                    continue
                                row["reclaimed_quota"] = max(current["reclaimed_quota"], row.get("reclaimed_quota", 0))
                                if current["shortened_exempt"]:
                                    row["shortened_exempt"] = 1
                                    row["expires_at"] = current["expires_at"] if not row["expires_at"] else min(
                                        current["expires_at"], row["expires_at"])
                                if current["audit_status"] == "exempt_upstream_exhausted":
                                    row["audit_status"] = "exempt_upstream_exhausted"
                        for field in ("used_valid", "calls_valid", "junk_strikes", "orphaned_locked_quota"):
                            row.pop(field, None)
                        dirty.add(("quota_grant", _key(row, keys)))
                    elif table == "discord_pre_blacklist":
                        self._merge_pre_blacklist_locked(conn, row, current, gone)
                        continue
                    elif table == "admin_passkeys":
                        # A late assertion on the other node cannot resurrect a revoked key.
                        if ("admin_passkey", row["id"]) in gone:
                            continue
                        if current:
                            if current["public_key_b64"] != row["public_key_b64"]:
                                raise ValueError("peer credential conflict")
                            if current["rp_id"] and row.get("rp_id") and current["rp_id"] != row["rp_id"]:
                                raise ValueError("peer credential RP conflict")
                            for col in ("rp_id", "attachment"):
                                row[col] = current[col] or row.get(col) or ""
                            for col in ("sign_count", "last_used_at", "updated_at"):
                                row[col] = max(current[col], row[col])
                    elif table == "admin_unlock_leases" and current:
                        # Revocation crosses epoch boundaries. Ordinary replication cannot
                        # change a lease's identity, version or epoch, even with a newer clock.
                        if current["revoked_at"] > 0:
                            continue
                        if row["revoked_at"] > 0:
                            row = dict(current, revoked_at=row["revoked_at"], revoked_reason=row["revoked_reason"],
                                       updated_at=max(current["updated_at"], row["updated_at"]))
                        elif current["admin_ver"] != row["admin_ver"]:
                            continue
                        elif current["write_epoch"] != row["write_epoch"]:
                            # Only the old writer's final, fenced snapshot can transfer a lease.
                            if row["write_epoch"] != fenced_epoch or current["write_epoch"] >= fenced_epoch:
                                continue
                        else:
                            row = {col: max(current[col], row[col])
                                   for col in ("last_active_at", "expires_at", "updated_at")}
                            if all(current[col] == value for col, value in row.items()):
                                continue
                    elif table == "system_settings" and values[0] in ("admin_sessions_ver", "admin_totp_last_step"):
                        if current and int(current["value"]) >= int(row["value"]):
                            continue
                    elif table == "admin_auth_nonces":
                        if current or row["expires_at"] <= time.time():
                            continue
                    elif table == "lottery_windows":
                        def rank(w):
                            return (w["status"] == "settled", w["settled_at"], w["created_at"], w["seed_hash"])
                        if current and rank(row) <= rank(current):
                            continue
                    elif table == "lottery_applications":
                        final = {"won", "lost", "disqualified"}
                        if current and ((current["status"] in final and row["status"] not in final)
                                        or (not (row["status"] in final and current["status"] not in final)
                                            and current["updated_at"] >= row["updated_at"])):
                            continue
                        if row["status"] not in final:
                            if gone.get(("lottery_app", ":".join(map(str, values))), -1) >= row["updated_at"]:
                                continue
                            if conn.execute("""SELECT 1 FROM lottery_windows
                                    WHERE pt_date=? AND window_idx=? AND status='settled'""", values[:2]).fetchone():
                                continue
                    elif table == "penalty_events":
                        if current:
                            continue
                    elif table == "penalty_appeals":
                        if current and current["resolved_at"] >= row["resolved_at"]:
                            continue
                    else:
                        kind = {"api_keys": "api_key", "discord_users": "discord_user",
                                "quota_tiers": "quota_tier", "model_buckets": "model_bucket"}.get(table)
                        if kind and gone.get((kind, str(values[0])), -1) >= row["updated_at"]:
                            continue
                        if table == "user_standing_ledger" and current:
                            row["ban_count"] = max(current["ban_count"], row["ban_count"])
                            row["permanent_banned"] = max(current["permanent_banned"], row["permanent_banned"])
                            if current["updated_at"] >= row["updated_at"]:
                                conn.execute("""UPDATE user_standing_ledger SET ban_count=?,permanent_banned=?
                                    WHERE discord_id=?""", (row["ban_count"], row["permanent_banned"], values[0]))
                        if current and current["updated_at"] >= row["updated_at"]:
                            continue
                        # A full snapshot can already carry the first session invalidation.
                        if table == "discord_users" and (not current or row.get("session_ver") != current["session_ver"]):
                            invalidated.add(row["discord_id"])
                        if table == "api_keys":
                            from .db import compute_key_id
                            if compute_key_id(row["key_value"]) != row["key_id"]:
                                raise ValueError("Peer key ID mismatch")
                            conflict = conn.execute("SELECT key_id FROM api_keys WHERE key_value=?", (row["key_value"],)).fetchone()
                            if conflict and conflict[0] != row["key_id"]:
                                raise ValueError("Peer key conflict")
                            row.pop("total_used", None)
                            dirty.add(("api_key_used", row["key_id"]))
                    if current:
                        fields = [c for c in row if c not in keys]
                        assignments = ",".join(c+"=?" for c in fields)
                        conn.execute(f"UPDATE {table} SET {assignments} WHERE {_where(keys)}",
                                     (*[row[c] for c in fields], *values))
                    else:
                        conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                                     tuple(row.values()))
            self.store._prune_admin_unlock_leases_locked(conn, time.time())
            for target in layout_targets:
                conn.execute("""DELETE FROM ui_layout_prefs WHERE rowid IN (
                    SELECT rowid FROM ui_layout_prefs WHERE subject_key=? AND surface=?
                    ORDER BY subject_gen DESC,reset_epoch DESC,updated_at DESC,revision DESC,page_id DESC,panel_id DESC
                    LIMIT -1 OFFSET 128)""", target)
            conn.execute("""DELETE FROM lottery_applications AS a WHERE status NOT IN ('won','lost','disqualified')
                AND EXISTS (SELECT 1 FROM peer_tombstones WHERE entity_type='lottery_app'
                    AND entity_key=a.pt_date||':'||a.window_idx||':'||a.discord_id AND deleted_at>=a.updated_at)
                AND NOT EXISTS (SELECT 1 FROM lottery_windows w WHERE w.pt_date=a.pt_date
                    AND w.window_idx=a.window_idx AND w.status='settled')""")
            for s in snapshot.get("peer_usage_shards", []):
                kind, natural = s["shard_kind"], s["natural_key"]
                if kind not in _COUNTERS or min(s["count_a"], s["count_b"]) < 0:
                    raise ValueError("Invalid peer counters")
                cur = conn.execute("""INSERT INTO peer_usage_shards VALUES (?,?,?,?,?,?)
                    ON CONFLICT(origin_node,shard_kind,natural_key) DO UPDATE SET
                    count_a=MAX(count_a,excluded.count_a), count_b=MAX(count_b,excluded.count_b),
                    updated_at=MAX(updated_at,excluded.updated_at)
                    WHERE count_a<excluded.count_a OR count_b<excluded.count_b""",
                    (s["origin_node"], kind, natural, s["count_a"], s["count_b"], s["updated_at"]))
                if cur.rowcount:
                    dirty.add((kind, natural))
            for s in snapshot.get("peer_grant_call_shards", []):
                natural = s["natural_key"]
                if min(s["v24_calls"], s["v24_cost"]) < 0:
                    raise ValueError("Invalid peer grant call counters")
                cur = conn.execute("""INSERT INTO peer_grant_call_shards VALUES (?,?,?,?,?)
                    ON CONFLICT(origin_node,natural_key) DO UPDATE SET
                    v24_calls=MAX(v24_calls,excluded.v24_calls), v24_cost=MAX(v24_cost,excluded.v24_cost),
                    updated_at=MAX(updated_at,excluded.updated_at)
                    WHERE v24_calls<excluded.v24_calls OR v24_cost<excluded.v24_cost
                       OR updated_at<excluded.updated_at""",
                    (s["origin_node"], natural, s["v24_calls"], s["v24_cost"], s["updated_at"]))
                if cur.rowcount:
                    dirty.add(("quota_grant", natural))
            for kind, natural in dirty:
                _materialize(conn, kind, natural)
            self._enforce_pre_blacklist_locked(conn, snapshot, invalidated)
            if any(row["key"] == "public_base_url" for row in snapshot.get("system_settings", ())):
                public = conn.execute("SELECT value FROM system_settings WHERE key='public_base_url'").fetchone()
                conn.commit()
                self.store.public_base_url = public[0] if public else ""
        # Freeze in the store's own transaction, after the imported reservations are visible.
        boot_seq = snapshot.get("node_boot_seq")
        if (isinstance(source, str) and _NODE.fullmatch(source) and source != self.config.node_id
                and re.fullmatch(r"[0-9]{1,19}", str(boot_seq)) and 0 < int(boot_seq) < 2**63
                and not self.is_fenced and self.is_draw_primary()):
            self.store.freeze_prior_boot(source, int(boot_seq))
        return {key: stamp for (kind, key), stamp in gone.items()
                if kind == "file" and (accept_accounts or not _account_path(key))}

    async def sync_admin(self, *, notify=False):
        """Ask the other node to pull committed changes. Only the normal pull path returns data."""
        if not self.enabled:
            return False
        async def run(client):
            if notify:
                resp = await self._get(client, "/__zy/peer/admin-changed", method="POST")
                return resp.json()["ok"]
            resp = await self._get(client, "/__zy/peer/snapshot?scope=admin")
            await asyncio.to_thread(self.merge, resp.json())
            return True
        try:
            async with asyncio.timeout(2.5 if notify else 2.0):
                if self.client is not None:
                    return await run(self.client)
                async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                    return await run(client)
        except Exception as exc:
            self.last_pull_error = "admin sync " + type(exc).__name__
            return False  # The scheduled snapshot still includes the entire mutation.

    async def _get(self, client, path, *, method="GET", body=b""):
        headers = signed_headers(self.config, path, method=method, body=body)
        if body:
            headers["Content-Type"] = "application/json"
        response = await client.request(method, self.config.url + path, headers=headers,
                                        content=body, follow_redirects=False)
        # Auth denials carry signed state (including newly revoked leases).
        if path != "/__zy/peer/admin-auth-rpc" or response.status_code not in (400, 401, 409):
            response.raise_for_status()
        node = response.headers.get("X-Egg-Peer-Node", "")
        mac = _response_mac(self.config, headers["X-Egg-Peer-Nonce"], node, response.content)
        if (not _NODE.fullmatch(node) or node == self.config.node_id
                or not hmac.compare_digest(response.headers.get("X-Egg-Peer-Sig", ""), mac)):
            raise ValueError("Unverified peer response")
        if path == "/__zy/peer/admin-auth-rpc" and node != json.loads(body)["target"]:
            raise ValueError("Unexpected auth authority")
        return response

    def schedule_mihomo_action(self, action):
        if self.enabled:
            task = asyncio.create_task(self.push_mihomo_action(action), name="peer-mihomo-action")
            self._action_tasks.add(task)
            task.add_done_callback(self._action_tasks.discard)

    async def push_mihomo_action(self, action):
        if not self.enabled:
            return False
        try:
            body = json.dumps(action, ensure_ascii=False, separators=(",", ":")).encode()
            # Preserve click order even if the first controller takes longer to respond.
            async with self._action_lock, asyncio.timeout(10):
                path = "/__zy/peer/mihomo-action"
                if self.client is not None:
                    response = await self._get(self.client, path, method="POST", body=body)
                else:
                    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                        response = await self._get(client, path, method="POST", body=body)
                ok = response.json().get("ok") is True
                self.last_mihomo_error = "" if ok else "Peer controller rejected action"
                return ok
        except Exception as exc:
            self.last_mihomo_error = type(exc).__name__
            return False

    async def apply_mihomo_action(self, action):
        from . import mihomo_mgr
        if not isinstance(action, dict):
            raise ValueError("Invalid action")
        if action.get("op") == "delays":
            mihomo_mgr.merge_delay_cache(action.get("delays"))
            return True
        name, group, flush = action.get("name"), action.get("group"), action.get("flush", False)
        if (action.get("op") != "select" or not isinstance(name, str) or not name.strip()
                or len(name) > 512 or not isinstance(flush, bool)
                or (group is not None and (not isinstance(group, str) or len(group) > 512))):
            raise ValueError("Invalid selection")
        async with httpx.AsyncClient(trust_env=False, timeout=5) as controller:
            ok, _ = await mihomo_mgr.select_mihomo_node(controller, name, group_name=group)
            if ok:
                self.store.set_settings({"mihomo_selected_node": name})
                if flush:
                    await mihomo_mgr.close_all_connections(controller)
            return ok

    async def _fetch_json(self, path):
        if not self.enabled:
            raise ValueError("Peer disabled")
        async def fetch(client):
            response = await self._get(client, path)
            return response.headers["X-Egg-Peer-Node"], response.json()
        async with asyncio.timeout(2.5):
            if self.client is not None:
                return await fetch(self.client)
            async with httpx.AsyncClient(trust_env=False, timeout=2.5) as client:
                return await fetch(client)

    def _cache_telemetry(self, node, data):
        if data and data.get("node_id") == node and data.get("captured_at", 0) >= self.remote_telemetry.get("captured_at", 0):
            self.remote_telemetry = data

    async def fetch_remote_telemetry(self):
        node, data = await self._fetch_json("/__zy/peer/status")
        self._cache_telemetry(node, data.get("telemetry"))
        self.last_peer_node_id = node
        return data.get("telemetry") or {}

    def _install_peer_file(self, entry, data):
        if not _account_path(entry["path"]):
            return _write_file(self.root, entry, data)
        # Recheck after download, in the same critical section as the replacement.
        with self.store._lock:
            if self.is_draw_primary():
                return False
            return _write_file(self.root, entry, data)

    async def _sync_files(self, client, entries, gone):
        local = await asyncio.to_thread(_manifest, self.root)
        changed = set()
        accounts = self.root / "aistudio" / "accounts"
        with self.store._lock:
            primary = self.is_draw_primary()
            for name, ts in gone.items():
                if primary and _account_path(name):
                    continue
                if name not in local and not name.endswith("/auth.json"):
                    continue
                path = safe_file(self.root, name, deleting=True)
                if path.is_file() and path.stat().st_mtime <= ts:
                    path.unlink()
                    changed.add(name)
                    if path.parent.parent == accounts:
                        with suppress(OSError):
                            path.parent.rmdir()
        registry = "aistudio/accounts/registry.json"
        for entry in sorted(entries, key=lambda e: (e["path"] == registry, e["path"])):
            name = entry["path"]
            account_file = _account_path(name)
            if account_file and primary:
                continue
            safe_file(self.root, name)
            old = local.get(name)
            if (entry["mtime"] <= gone.get(name, -1) or entry["size"] > _MAX_FILE
                    or old and (entry["sha256"] == old["sha256"]
                                or not account_file and entry["mtime"] <= old["mtime"])):
                continue
            resp = await self._get(client, "/__zy/peer/file?" + urlencode({"path": name}))
            if await asyncio.to_thread(self._install_peer_file, entry, resp.content):
                changed.add(name)
        if changed and self.on_files:
            await self.on_files(changed)

    async def _pull(self, client, quick):
        since = self._since if self.pull_count % 20 else 0
        metrics_since = since
        if since:
            # Include the entire lifetime of any draw we still consider pending.
            # Never accept a settled window without its applications and grants.
            with closing(self.store._connect()) as conn:
                earliest = conn.execute(
                    "SELECT MIN(start_ts) FROM lottery_windows WHERE status='pending'"
                ).fetchone()[0]
            if earliest is not None:
                since = min(since, earliest)
        resp = await self._get(client, f"/__zy/peer/snapshot?since={since}&metrics_since={metrics_since}")
        data = resp.json()
        if data["node_id"] != resp.headers["X-Egg-Peer-Node"]:
            raise ValueError("Peer identity mismatch")
        if not self._last_primary:
            self.evaluate_tunnel()
        # A peer cannot change its own authority and install credentials in one snapshot.
        account_source = not self.is_draw_primary() and data["node_id"] == self.designated_primary()
        gone = await asyncio.to_thread(self.merge, data)
        self._cache_telemetry(data["node_id"], data.get("telemetry"))
        remote = data.get("telemetry") or {}
        ready = (data["node_id"] == self.designated_primary() and remote.get("is_primary", True)
                 and remote.get("tunnel_state", "active") == "active")
        self.evaluate_tunnel(True if ready else None)
        if not quick:
            entries = data["files"]
            if not account_source or data["node_id"] != self.designated_primary():
                entries = [entry for entry in entries if not _account_path(entry["path"])]
                gone = {name: ts for name, ts in gone.items() if not _account_path(name)}
            await self._sync_files(client, entries, gone)
        self.last_peer_node_id = data["node_id"]
        self._since = max(0.0, float(data["ts"]) - 120)
        self.last_pull_ok_at = time.time()
        self.last_pull_error = ""
        self.pull_count += 1

    async def pull(self, *, quick: bool = False, before_draw: bool = False, force: bool = False) -> bool:
        if not self.enabled:
            return False

        async def run():
            async with self._pull_lock:
                if quick and not before_draw and not force and time.monotonic() - self._last_fast < 2:
                    return
                if quick:
                    self._last_fast = time.monotonic()
                if self.client is not None:
                    await self._pull(self.client, quick)
                else:
                    async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                        await self._pull(client, quick)

        try:
            await asyncio.wait_for(run(), timeout=2.5 if quick else 45)
            return True
        except Exception as exc:
            self.last_pull_error = type(exc).__name__
            if isinstance(exc, httpx.HTTPStatusError):
                self.last_pull_error += f" HTTP {exc.response.status_code}"
            return False

    async def tick(self, now=None):
        ts = time.time() if now is None else now
        await self.check_primary(now=ts)
        refreshed = False
        if not self.is_fenced:
            with closing(self.store._connect()) as conn:
                due = conn.execute("SELECT MIN(end_ts) FROM lottery_windows WHERE status='pending' AND end_ts<=?",
                                   (ts,)).fetchone()[0]
            if due is not None and (self.is_draw_primary() or self.can_take_over_draw(ts, due)):
                await self.store.refresh_upstream_matrix(sync_caps=True)
                if self.enabled:
                    await self.pull(force=True, before_draw=True)
                refreshed = True
        # Use the post-refresh clock so sampled_at cannot be newer than settlement.
        return self.store.tick_lottery_and_audits(now=now, peer_ready=refreshed)

    async def _loop(self):
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            self.client = client
            try:
                while True:
                    await self.pull()
                    await asyncio.sleep(min(10, max(3, self.config.interval)))
            finally:
                self.client = None

    def start(self):
        self.evaluate_tunnel()
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="egg-peer-pull")

    async def stop(self):
        pending = list(self._action_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None


def register_peer_routes(router: APIRouter, get_store):
    def missing():
        return JSONResponse({"error": "not found"}, status_code=404, headers={"Cache-Control": "no-store"})

    async def serve(request: Request):
        from . import vps_monitor
        peer = get_store().peer
        path = request.url.path
        raw_query = request.scope["query_string"].decode("latin1")
        target = path + ("?" + raw_query if raw_query else "")
        if not peer.authenticate(request.headers, target, await request.body(), request.method):
            return missing()
        try:
            endpoint_name = path.split("/")[-1]
            if endpoint_name == "admin-auth-rpc":
                data = await request.json()
                if not isinstance(data, dict):
                    return missing()
                result = await asyncio.to_thread(peer._execute_admin_auth, data.get("op"), data.get("payload", {}),
                                                 data.get("target"))
                response = JSONResponse(result, status_code=result.get("status", 409))
            elif endpoint_name in ("fence-epoch", "replicate-lease", "settle-lease", "reserve-lease", "promote"):
                try:
                    response = JSONResponse(await peer.lease_rpc(endpoint_name, await request.json(), request.headers.get("X-Egg-Peer-Node", "")))
                except PermissionError as exc:
                    response = JSONResponse({"error": str(exc) or "not_primary"}, status_code=409)
                except ValueError as exc:
                    response = JSONResponse({"error": str(exc)}, status_code=400)
            elif path.endswith("/mihomo-action"):
                response = JSONResponse({"ok": await peer.apply_mihomo_action(await request.json())})
            elif path.endswith("/file"):
                data, _ = await asyncio.to_thread(_read_file, peer.root, request.query_params.get("path", ""))
                response = Response(data, media_type="application/octet-stream")
            elif path.endswith("/cluster-changed"):
                response = JSONResponse({"ok": await peer.pull(quick=False)})
            elif path.endswith("/admin-changed"):
                response = JSONResponse({"ok": await peer.sync_admin()})
            elif path.endswith("/snapshot") and request.query_params.get("scope") == "admin":
                response = JSONResponse(await asyncio.to_thread(peer.admin_snapshot))
            elif path.endswith("/snapshot"):
                since = float(request.query_params.get("since", "0"))
                if not math.isfinite(since) or since < 0:
                    return missing()
                metrics_since = float(request.query_params.get("metrics_since", since))
                if not math.isfinite(metrics_since) or metrics_since < 0:
                    return missing()
                response = JSONResponse(await asyncio.to_thread(peer.snapshot, since, metrics_since=metrics_since))
            else:
                telemetry = await asyncio.to_thread(vps_monitor.local_telemetry, peer.store)
                response = JSONResponse({**peer.status(), "telemetry": telemetry})
        except (ValueError, OSError):
            return missing()
        nonce = request.headers["X-Egg-Peer-Nonce"]
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Egg-Peer-Node"] = peer.config.node_id
        response.headers["X-Egg-Peer-Sig"] = _response_mac(peer.config, nonce, peer.config.node_id, response.body)
        return response

    for endpoint in ("status", "snapshot", "file"):
        router.add_api_route("/__zy/peer/" + endpoint, serve, methods=["GET"], include_in_schema=False)
    for endpoint in (
        "cluster-changed",
        "admin-changed",
        "admin-auth-rpc",
        "mihomo-action",
        "fence-epoch",
        "replicate-lease",
        "settle-lease",
        "reserve-lease",
        "promote",
    ):
        router.add_api_route("/__zy/peer/" + endpoint, serve, methods=["POST"], include_in_schema=False)
