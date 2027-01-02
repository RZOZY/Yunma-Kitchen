"""Standalone by default. Only an explicitly supplied PeerConfig can enable replication."""
from __future__ import annotations

import asyncio
import hmac
import json
import math
import os
import re
import socket
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, suppress
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from ._db.layout_prefs import layout_subject, save_subject, valid_panel, valid_subject
from ._peer import merge_rules
from .lease_rpc import LeaseRPC

# Keep the original module as the lookup point for callers and patched helpers.
from ._peer.crypto_files import (
    PeerConfig, _MAX_FILE, _NODE, _account_path, _manifest, _read_file, _response_mac,
    _signature, _write_file, safe_file, signed_headers,
)
from ._peer.merge_rules import (
    RETENTION_SEC, RETIRED_VPS_NODES_SQL, _CLOCKS, _COUNTERS, _LOCAL_SETTINGS, _PURGE_CLOCKS, _TABLES,
    _TRANSIENT_TOMBSTONES, _accept_layout_version, _grant_status_rank, _key, _layout_rank, _materialize, _seed, _subject_rank,
    _valid_layout_row, _where,
)

_TICK_RETRY_LIMIT = 32
_TICK_RETRY_SECONDS = 3.0


class PeerSync(LeaseRPC):
    def __init__(self, store, root: Path, config: PeerConfig | None = None):
        self.store, self.root = store, root
        # Restored hosts may still have stale peer credentials and roles in their environment.
        if config is None:
            node = os.getenv("GATEWAY_NODE_ID", "").strip() or socket.gethostname()
            config = PeerConfig(node, "primary", "", "")
        self.config = config
        self.enabled = self.config.enabled
        self._seen = {}
        self._lock = threading.Lock()
        self._pull_lock = asyncio.Lock()
        self._retry_lock = asyncio.Lock()
        self._retry_cursor = ""
        self._action_lock = asyncio.Lock()
        self._action_tasks: set[asyncio.Task] = set()
        self.last_mihomo_error = ""
        self._task = None
        self._last_fast = -math.inf
        self._since = 0.0
        self._full_pull_ack = {}
        self._confirmed_through = 0.0
        self._peer_pending_lease_ids: frozenset[str] | None = None
        self._next_prune = 0.0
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
        if not self.enabled:
            self.is_fenced = False
        # Warm the host policy once after schema initialization, before requests.
        self.store.public_base_url = self.store.get_setting("public_base_url", "")

    def _recover_local_boot(self):
        # LeaseRPC.start_boot holds the exclusive gateway lock throughout recovery.
        if self.enabled:
            return super()._recover_local_boot()
        self.store.freeze_prior_boot(self.config.node_id, self.node_boot_seq,
                                     exclude_ids=self.pending_lease_ids(), include_foreign=True)

    def explicit_auth_primary(self) -> str:
        if not self.enabled:
            return self.config.node_id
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
        if state != "active" and (not self.enabled or state not in {"standby", "failover"}):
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
        if not self.enabled:
            return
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
        if not self.enabled:
            if target_node_id != local:
                raise ValueError("未知的主站节点")
            self.evaluate_tunnel()
            return self.status()
        if not target_node_id or not _NODE.fullmatch(target_node_id):
            raise ValueError("未知的主站节点")
        with closing(self.store._connect()) as conn:
            if conn.execute(f"{RETIRED_VPS_NODES_SQL} AND entity_key=?", (target_node_id,)).fetchone():
                raise ValueError("未知的主站节点")
            known = {local}
            known.update((self.last_peer_node_id, self.designated_primary(),
                          os.getenv("GATEWAY_DEFAULT_PRIMARY", "").strip()))
            if not self.last_peer_node_id:
                # Permit initial configuration before the first successful pull.
                known.add(target_node_id)
            elif target_node_id not in known and conn.execute(
                "SELECT 1 FROM vps_metrics_history WHERE node_id=? LIMIT 1", (target_node_id,)
            ).fetchone():
                known.add(target_node_id)
            if target_node_id not in known:
                raise ValueError("未知的主站节点")
        if target_node_id == local:
            await self.promote(emergency=confirm_old_primary_halted)
        self.evaluate_tunnel()
        self.store.set_settings({"cluster_primary_node": target_node_id})
        self.evaluate_tunnel()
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

    def prune_terminal_tables(self, now=None):
        from .db import pt_date_key

        ts = time.time() if now is None else now
        cutoff_ts = ts - RETENTION_SEC
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            if self.is_fenced or not self.is_draw_primary():
                return
            conn.execute("BEGIN IMMEDIATE")
            merge_rules._archive_shards(conn, pt_date_key(cutoff_ts), ts)
            pending = self._peer_pending_lease_ids if self.enabled else frozenset()
            if pending is not None and (not self.enabled or self._confirmed_through > cutoff_ts):
                self.store._prune_terminal_leases_locked(conn, cutoff_ts, ts, pending)
            horizon = min(cutoff_ts, self._confirmed_through) if self.enabled else cutoff_ts
            conn.execute("DELETE FROM peer_tombstones WHERE entity_type IN (?,?) AND deleted_at<?",
                         (*_TRANSIENT_TOMBSTONES, horizon))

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
        if op == "get_devices":
            return {"devices": self.store.list_active_admin_devices(**payload)}
        if op == "revoke_devices":
            return self.store.revoke_admin_devices(**payload)
        if op == "create_lease":
            return {"lease": self.store.create_admin_unlock_lease(**payload)}
        if op == "redeem_ssh_sso":
            return {"lease": self.store.redeem_ssh_sso(**payload)}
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
            if "usable_rp_ids" in payload:
                usable_rp_ids = payload["usable_rp_ids"]
                if (not isinstance(usable_rp_ids, list)
                        or any(type(rp_id) is not str for rp_id in usable_rp_ids)):
                    raise ValueError("invalid usable RP IDs")
            result = self.store.admin_change(**payload)
            return result if isinstance(result, dict) else {"ver": result}
        return {"ok": False, "status": 400, "code": "invalid_auth_op"}

    @staticmethod
    def _read_only_auth(op, payload):
        return isinstance(payload, dict) and (
            op == "get_devices"
            or (op == "get_state" and payload.get("read_only"))
            or (op == "verify_portal_admin" and payload.get("allow_trusted_browser") and not payload.get("touch"))
        )

    def _execute_admin_auth(self, op, payload, target=None):
        from ._db.admin_settings import AdminLocked, Last2FAProtected

        # Serialize the authority check, operation and response with fence-epoch.
        # The route must never recursively forward a peer's request.
        with self.store._lock:
            if not self.is_auth_primary() or (target is not None and target != self.config.node_id):
                return {"ok": False, "code": "not_auth_primary"}
            try:
                if not isinstance(payload, dict):
                    raise TypeError("invalid payload")
                result = self._admin_auth_operation(op, payload)
            except AdminLocked:
                result = {"ok": False, "status": 401, "code": "admin_locked"}
            except Last2FAProtected as exc:
                result = {"ok": False, "status": 409, "code": exc.code, "message": str(exc)}
            except ValueError as exc:
                result = {"ok": False, "status": 409, "code": "admin_auth_rejected", "message": str(exc)}
            except (KeyError, TypeError, AttributeError, OverflowError, sqlite3.IntegrityError):
                result = {"ok": False, "status": 400, "code": "invalid_auth_payload"}
            reply = {"ok": True, "status": 200, **result, "write_epoch": self.current_write_epoch}
            if self._read_only_auth(op, payload):
                # Keep signed node verification without transferring the entire lease table on a poll.
                reply["snapshot"] = {"node_id": self.config.node_id}
            elif op != "verify_portal_admin" or target is not None:
                reply["snapshot"] = self.admin_snapshot()
            return reply

    async def _run_admin_auth(self, op, payload, target=None):
        result = await asyncio.to_thread(self._execute_admin_auth, op, payload, target)
        if op == "revoke_devices" and result.get("ok"):
            await self.sync_admin(notify=True)
        return result

    async def admin_auth_rpc(self, op, payload):
        """Return a primary decision and its HTTP status. Never authorize from a standby cache."""
        if not self.enabled:
            return await self._run_admin_auth(op, payload)
        unavailable = {"ok": False, "status": 503, "code": "cluster_auth_unavailable"}
        try:
            if self.is_auth_primary():
                result = await self._run_admin_auth(op, payload)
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
            if not self._read_only_auth(op, payload):
                await asyncio.to_thread(self.merge, result["snapshot"])
            return result
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError,
                sqlite3.Error) as exc:
            self.last_pull_error = "admin auth " + type(exc).__name__
            return unavailable

    def snapshot(self, since=0.0, *, metrics_since=None):
        from . import vps_monitor
        result = {"node_id": self.config.node_id, "node_boot_seq": self.node_boot_seq, "ts": time.time(),
                  "full_pull_ack": self._full_pull_ack,
                  "telemetry": vps_monitor.local_telemetry(self.store)}
        with closing(self.store._connect()) as conn:
            conn.execute("BEGIN")
            # Always send the complete queue, including on incremental pulls.
            result["pending_lease_ids"] = sorted(self.pending_lease_ids(conn))
            result["vps_metrics_history"] = [dict(row) for row in conn.execute(
                f"SELECT * FROM vps_metrics_history WHERE updated_at>? AND node_id NOT IN ({RETIRED_VPS_NODES_SQL})",
                (since if metrics_since is None else metrics_since,))]
            for table in (*_TABLES, "peer_tombstones", "peer_usage_shards", "peer_grant_call_shards"):
                clock = _CLOCKS.get(table, "updated_at")
                # Explicit changes to a pending schedule need not advance created_at.
                lower = 0 if table == "lottery_windows" else since
                sql = f"SELECT * FROM {table} WHERE {clock}>=?"
                params = (lower,)
                if table == "system_settings":
                    sql += f" AND key NOT IN ({','.join('?' for _ in _LOCAL_SETTINGS)})"
                    params += _LOCAL_SETTINGS
                elif table == "peer_tombstones":
                    sql += " OR entity_type='retired_vps_node' ORDER BY entity_type, entity_key"
                result[table] = [dict(row) for row in conn.execute(sql, params)]
        result["files"] = list(_manifest(self.root).values())
        return result

    def _merge_pre_blacklist_locked(self, conn, row, current, gone):
        return merge_rules._merge_pre_blacklist_locked(self.store, conn, row, current, gone)

    def _enforce_pre_blacklist_locked(self, conn, snapshot, invalidated):
        return merge_rules._enforce_pre_blacklist_locked(self.store, conn, snapshot, invalidated)

    def merge(self, snapshot, *, fenced_epoch=None):
        source = snapshot.get("node_id")
        from_primary = not self.is_draw_primary() and source == self.designated_primary()
        dirty = set()
        settled_leases = []
        with self.store._lock:
            with closing(self.store._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                confirmed_cutoff = min(time.time() - RETENTION_SEC, self._confirmed_through)
                for t in snapshot.get("peer_tombstones", []):
                    if t["entity_type"] in _TRANSIENT_TOMBSTONES and t["deleted_at"] < confirmed_cutoff:
                        continue  # Don't reimport already confirmed deletions from a standby.
                    if not from_primary and t["entity_type"] == "file" and _account_path(t["entity_key"]):
                        continue
                    conn.execute("""INSERT INTO peer_tombstones VALUES(?,?,?,?)
                        ON CONFLICT(entity_type,entity_key) DO UPDATE SET deleted_at=excluded.deleted_at,
                        origin_node=excluded.origin_node WHERE deleted_at<excluded.deleted_at""",
                        (t["entity_type"], t["entity_key"], t["deleted_at"], t["origin_node"]))
                conn.execute(f"DELETE FROM vps_metrics_history WHERE node_id IN ({RETIRED_VPS_NODES_SQL})")
                if snapshot.get("vps_metrics_history"):
                    self.store.merge_vps_rows(conn, snapshot["vps_metrics_history"])
                gone = {(t[0], t[1]): t[2] for t in conn.execute("SELECT * FROM peer_tombstones")}
                invalidated = merge_rules._apply_tombstones(self.store, conn, gone)
                incoming_cutoff, incoming_cutoff_ts = merge_rules._incoming_archive(snapshot)
                effective_cutoff = max(merge_rules._archive_cutoff(conn), incoming_cutoff)
                layout_targets = merge_rules._merge_tables(
                    self, conn, snapshot, gone, invalidated, dirty,
                    fenced_epoch=fenced_epoch, effective_cutoff=effective_cutoff,
                    from_primary=from_primary, settled_leases=settled_leases,
                )
                self.store._prune_admin_unlock_leases_locked(conn, time.time())
                merge_rules._prune_layout_and_applications(conn, layout_targets)
                merge_rules._merge_shards(conn, snapshot, dirty)
                for kind, natural in dirty:
                    _materialize(conn, kind, natural, cutoff_pt=effective_cutoff)
                if incoming_cutoff and incoming_cutoff > merge_rules._archive_cutoff(conn):
                    merge_rules._archive_shards(conn, incoming_cutoff, incoming_cutoff_ts)
                elif effective_cutoff:
                    # A delayed grant can become terminal after the watermark arrived.
                    archived = []
                    for kind, natural in dirty:
                        if kind != "quota_grant" or natural >= effective_cutoff:
                            continue
                        if conn.execute("""SELECT 1 FROM quota_grants WHERE pt_date=? AND window_idx=?
                                AND discord_id=? AND bucket_id=? AND status!='active' AND NOT EXISTS (
                                    SELECT 1 FROM quota_grant_leases WHERE natural_key=? AND state='reserved')""",
                                        (*natural.split("|"), natural)).fetchone():
                            archived.append((natural,))
                    merge_rules._discard_grant_shards(conn, archived)
                self._enforce_pre_blacklist_locked(conn, snapshot, invalidated)
                remote_pending = self._remote_pending(snapshot)
                if remote_pending is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO gateway_local VALUES('peer_pending_lease_ids',?)",
                        (json.dumps(sorted(remote_pending)),),
                    )
                if any(row["key"] == "public_base_url" for row in snapshot.get("system_settings", ())):
                    public = conn.execute("SELECT value FROM system_settings WHERE key='public_base_url'").fetchone()
                    conn.commit()
                    self.store.public_base_url = public[0] if public else ""
            self._clear_retired_telemetry({key for kind, key in gone if kind == "retired_vps_node"})
            for lease_id, result in settled_leases:
                self.store._forget_lease(lease_id, result)
            if remote_pending is not None:
                self._peer_pending_lease_ids = remote_pending
        return {key: stamp for (kind, key), stamp in gone.items()
                if kind == "file" and (from_primary or not _account_path(key))}

    @staticmethod
    def _remote_pending(snapshot):
        # A legacy or malformed snapshot cannot attest that the remote queue is empty.
        pending = snapshot.get("pending_lease_ids")
        if isinstance(pending, list) and all(isinstance(lid, str) for lid in pending):
            return frozenset(pending)
        return None

    def _recover_remote_boot(self, snapshot):
        pending = self._remote_pending(snapshot)
        source = snapshot.get("node_id")
        boot_seq = snapshot.get("node_boot_seq")
        if (self.enabled and pending is not None
                and isinstance(source, str) and _NODE.fullmatch(source) and source != self.config.node_id
                and re.fullmatch(r"[0-9]{1,19}", str(boot_seq)) and 0 < int(boot_seq) < 2**63
                and not self.is_fenced and self.is_draw_primary()):
            self.store.freeze_prior_boot(source, int(boot_seq), exclude_ids=pending | self.pending_lease_ids())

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

    def _clear_retired_telemetry(self, retired):
        if self.remote_telemetry.get("node_id") in retired:
            self.remote_telemetry = {}
        if self.last_peer_node_id in retired:
            self.last_peer_node_id = ""

    def _cache_telemetry(self, node, data):
        # Serialize status responses with snapshot merges, including in-flight requests.
        with self.store._lock, closing(self.store._connect()) as conn:
            retired = {row[0] for row in conn.execute(RETIRED_VPS_NODES_SQL)}
            self._clear_retired_telemetry(retired)
            if node in retired or (data and data.get("node_id") != node):
                return {}
            self.last_peer_node_id = node
            if data and data.get("captured_at", 0) >= self.remote_telemetry.get("captured_at", 0):
                self.remote_telemetry = data
            return data or {}

    async def fetch_remote_telemetry(self):
        node, data = await self._fetch_json("/__zy/peer/status")
        return self._cache_telemetry(node, data.get("telemetry"))

    def _install_peer_file(self, entry, data):
        # Resolve the public write hook at installation time, including after a download.
        from . import peer_sync

        if not _account_path(entry["path"]):
            return peer_sync._write_file(self.root, entry, data)
        # Recheck after download, in the same critical section as the replacement.
        with self.store._lock:
            if self.is_draw_primary():
                return False
            return peer_sync._write_file(self.root, entry, data)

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
        await asyncio.to_thread(self._recover_remote_boot, data)
        if not quick:
            entries = data["files"]
            if not account_source or data["node_id"] != self.designated_primary():
                entries = [entry for entry in entries if not _account_path(entry["path"])]
                gone = {name: ts for name, ts in gone.items() if not _account_path(name)}
            await self._sync_files(client, entries, gone)
        remote = self._cache_telemetry(data["node_id"], data.get("telemetry"))
        ready = (remote.get("node_id") == self.designated_primary() and remote.get("is_primary", True)
                 and remote.get("tunnel_state", "active") == "active")
        self.evaluate_tunnel(True if ready else None)
        # Only acknowledge a completed full pull. An incremental response may
        # omit an old deletion, and merely serving a snapshot proves no receipt.
        if not since:
            self._full_pull_ack = {data["node_id"]: float(data["ts"])}
        ack = data.get("full_pull_ack", {}).get(self.config.node_id, 0.0)
        with self.store._lock:
            self._confirmed_through = min(self._full_pull_ack.get(data["node_id"], 0.0), ack)
            self._peer_pending_lease_ids = self._remote_pending(data)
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
        with suppress(TimeoutError):
            async with asyncio.timeout(_TICK_RETRY_SECONDS):
                await self.retry_settlements(limit=_TICK_RETRY_LIMIT)
        refreshed = False
        if not self.is_fenced:
            if self.is_draw_primary():
                self.store.refund_orphaned_locked_leases(now=ts)
                if ts >= self._next_prune:
                    await asyncio.to_thread(self.prune_terminal_tables, ts)
                    self._next_prune = ts + 3600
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
        return JSONResponse({"error": "not found"}, status_code=404)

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
                result = await peer._run_admin_auth(data.get("op"), data.get("payload", {}), data.get("target"))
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
