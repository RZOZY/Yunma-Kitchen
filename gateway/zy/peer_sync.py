"""Compatibility entry point for local gateway services. No peer transport."""
from __future__ import annotations

import asyncio
import math
import os
import socket
import sqlite3
from pathlib import Path

from .local_runtime import LocalRuntime
# These helpers still look up config validation and historical shard metadata here.
from ._peer.crypto_files import PeerConfig, _NODE
from ._peer.merge_rules import _COUNTERS, _where


class PeerSync(LocalRuntime):
    def __init__(self, store, root: Path, config: PeerConfig | None = None):
        node = config.node_id if config else os.getenv("GATEWAY_NODE_ID", "").strip()
        super().__init__(store, root, PeerConfig(node or socket.gethostname(), "primary", "", ""))

    def status(self):
        return {"enabled": False, "mode": self.mode, "node_id": self.config.node_id}

    # Existing write paths call these hooks unconditionally.
    def schedule_notify(self):
        pass

    def schedule_mihomo_action(self, action):
        pass

    def deleted_file(self, name):
        pass

    def bump(self, conn, kind, key, now, a=1, b=0):
        pass

    def rotate(self, conn, old, new, ts):
        pass

    async def pull(self, **kwargs):
        # Legacy manual lottery actions request a refresh before drawing.
        return True

    def start(self):
        pass

    async def stop(self):
        pass

    def tombstone(self, conn, kind, key, ts, *, persist=False):
        if persist or kind == "admin_passkey":
            conn.execute("""INSERT INTO peer_tombstones VALUES(?,?,?,?)
                ON CONFLICT(entity_type,entity_key) DO UPDATE SET deleted_at=excluded.deleted_at,
                origin_node=excluded.origin_node WHERE excluded.deleted_at>deleted_at""",
                         (kind, key, ts, self.config.node_id))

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

    def _execute_admin_auth(self, op, payload):
        from ._db.admin_settings import AdminLocked, Last2FAProtected

        with self.store._lock:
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
            return {"ok": True, "status": 200, **result, "write_epoch": self.current_write_epoch}

    async def admin_auth_rpc(self, op, payload):
        return await asyncio.to_thread(self._execute_admin_auth, op, payload)
