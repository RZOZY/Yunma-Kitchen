"""Two-node lease transport. Never await a peer while holding the SQLite writer."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import closing
from dataclasses import asdict
from functools import cached_property
from weakref import WeakValueDictionary

import httpx

from ._db.models import AccessDecision, QuotaReservation
from .lottery_engine import inspect_request_for_junk, JunkCheckResult
from .token_estimator import request_budget


class LeaseRPC:
    _boot_lock = None
    node_boot_seq = 0
    current_write_epoch = 1
    is_fenced = False

    def load_epoch(self):
        with closing(self.store._connect()) as conn:
            values = dict(conn.execute("SELECT key,value FROM gateway_local"))
        self.current_write_epoch = int(values.get("epoch", 1))
        self.is_fenced = values.get("fenced") == "1"

    @cached_property
    def _pending_reservations(self):
        # Retrying a standby settlement should update any still-live caller without retaining it.
        return WeakValueDictionary()

    def start_boot(self):
        self.root.mkdir(parents=True, exist_ok=True)
        handle = (self.root / "gateway.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.store._lock, closing(self.store._connect()) as conn, conn:
                self.node_boot_seq = int(conn.execute("""INSERT INTO gateway_local VALUES('boot',1)
                    ON CONFLICT(key) DO UPDATE SET value=value+1 RETURNING value""").fetchone()[0])
            self.load_epoch()
            self.store.freeze_prior_boot(self.config.node_id, self.node_boot_seq)
        except BaseException:
            handle.close()
            raise
        self._boot_lock = handle

    def close_boot(self):
        if self._boot_lock:
            self._boot_lock.close()
            self._boot_lock = None

    def _install_epoch(self, target, epoch, *, emergency=False, received_fence=False):
        with self.store._lock:
            if epoch <= self.current_write_epoch:
                raise ValueError("过期的主站切换请求")
            fenced = target != self.config.node_id
            now = time.time()
            with closing(self.store._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                if emergency and not fenced and not received_fence:
                    # A standby can have replicated newer leases since its last local
                    # epoch installation. An offline takeover must not reuse their epoch.
                    latest = conn.execute("SELECT MAX(write_epoch) FROM admin_unlock_leases").fetchone()[0]
                    epoch = max(epoch, (latest or 0) + 1)
                    conn.execute("""UPDATE quota_grants SET status='expired_cluster_failover',
                        audit_status='exempt_outage',updated_at=? WHERE status='active'""", (now,))
                if emergency:
                    # A retried fence may already have transferred leases before the
                    # operator requested emergency takeover. Do not honor those either.
                    conn.execute("""UPDATE admin_unlock_leases SET revoked_at=?,revoked_reason='emergency',
                        updated_at=? WHERE write_epoch=? AND revoked_at=0 AND expires_at>?""",
                        (now, now, epoch, now))
                elif not received_fence:
                    # Only the outgoing writer selects surviving sessions. A standby
                    # must never advance extra leases from its own stale replica.
                    self.store.advance_active_leases_epoch(conn, self.current_write_epoch, epoch, now)
                conn.executemany("INSERT OR REPLACE INTO gateway_local VALUES(?,?)",
                                 [("epoch", epoch), ("fenced", int(fenced))])
                conn.execute("INSERT OR REPLACE INTO system_settings(key,value,updated_at) VALUES(?,?,?)",
                             ("cluster_primary_node", target, now))
            self.current_write_epoch, self.is_fenced = epoch, fenced
        self.evaluate_tunnel()

    async def _post_peer(self, endpoint, payload):
        async def send(client):
            response = await self._get(client, "/__zy/peer/" + endpoint, method="POST",
                                       body=json.dumps(payload, separators=(",", ":")).encode())
            return response.json()
        if self.client is not None:
            return await send(self.client)
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            return await send(client)

    async def promote(self, emergency=False):
        if self.is_auth_primary() and self.is_draw_primary():
            return
        try:
            fence = await self._post_peer("fence-epoch", {"target": self.config.node_id, "emergency": emergency})
        except httpx.TransportError as exc:
            if not emergency:
                raise ValueError("旧主站未确认隔离，无法切换") from exc
            self._install_epoch(self.config.node_id, self.current_write_epoch+1, emergency=True)
            return
        # The old primary fenced all writes before sampling its final snapshot.
        epoch = int(fence["epoch"])
        with self.store._lock:
            if epoch <= self.current_write_epoch:
                raise ValueError("过期的主站切换请求")
            self.merge(fence["snapshot"], fenced_epoch=None if emergency else epoch)
            self._install_epoch(self.config.node_id, epoch, emergency=emergency, received_fence=True)
        self.store.freeze_prior_boot(self.config.node_id, self.node_boot_seq)
        if fence.get("snapshot") and fence["snapshot"].get("node_id"):
            self.store.freeze_prior_boot(fence["snapshot"]["node_id"], fence["snapshot"].get("node_boot_seq", 0))

    async def _replicate(self, res):
        with closing(self.store._connect()) as conn:
            lease = dict(conn.execute("SELECT * FROM quota_grant_leases WHERE lease_id=?", (res.lease_id,)).fetchone())
        try:
            ack = await self._post_peer("replicate-lease", {"lease": lease})
            if not ack.get("ok"):
                raise ValueError("Lease replication rejected")
        except httpx.TransportError:
            # Only an isolated writer can continue. Emergency takeover invalidates all old balances.
            self.last_pull_error = "replication offline"
            if lease["origin_node"] != self.config.node_id:
                raise
        if not self.is_draw_primary() or res.write_epoch != self.current_write_epoch:
            raise PermissionError("not_primary")

    async def _reserve_primary(self, api_key, model, **kwargs):
        decision = self.store.acquire_quota_slot(api_key, model, **kwargs)
        if decision.allowed and self.enabled:
            try:
                await self._replicate(decision.reservation)
            except BaseException:
                await self.finish_request(decision.reservation, False)
                raise
        return decision

    async def reserve_request(self, api_key, model, *, request_body=b"", protocol="openai",
                              client_ua=None, client_ip=""):
        args = dict(client_ua=client_ua, client_ip=client_ip, protocol=protocol)
        lease_id = uuid.uuid4().hex
        local = self.is_draw_primary()
        try:
            if local:
                return await self._reserve_primary(api_key, model, request_body=request_body, **args)
            key = self.store.get_key_by_value(api_key)
            if not key:
                return AccessDecision(False, 401, "authentication_error", "密钥无效")
            ok, code, error, message, policy = self.store.check_non_gen_key_access(key)
            if not ok and error != "no_active_claim":
                return AccessDecision(False, code, error, message)
            if not policy["is_admin"]:
                risk = self.store.evaluate_and_record_coding_risk(key, **args, request_body=request_body)
                if risk["blocked"]:
                    return AccessDecision(False, 403, risk["reason_code"], risk["message"], ua_flagged=True)
            # Do not transfer prompts, API tokens, or payload logs to the quota authority.
            junk = inspect_request_for_junk(request_body, protocol=protocol,
                                            subject_id=policy["subject_id"], now=time.time())
            result = await self._post_peer("reserve-lease", dict(
                key_id=key["key_id"], model=model, origin_boot_seq=self.node_boot_seq,
                budget=request_budget(request_body, protocol), lease_id=lease_id,
                junk=asdict(junk), **args))
            if result["reservation"]:
                reservation = result["reservation"]
                reservation.setdefault("reserve_cost", reservation.get("ticket_cost", 1))
                result["reservation"] = QuotaReservation(**reservation)
            return AccessDecision(**result)
        except (ValueError, httpx.HTTPError, PermissionError, asyncio.CancelledError) as exc:
            if not local:
                self._enqueue(dict(lease_id=lease_id, state="released"))
            if isinstance(exc, asyncio.CancelledError):
                raise
            return AccessDecision(False, 503, "cluster_sync_degraded", "主站暂时无法确认额度，请稍后重试。")

    def _enqueue(self, payload):
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO pending_settlements VALUES(?,?)",
                         (payload["lease_id"], json.dumps(payload)))

    def link_pending_log(self, lease_id, log_id):
        # A disconnected standby logs immediately. Repair its local row on acknowledgement.
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            conn.execute("""UPDATE pending_settlements SET payload=json_set(payload,'$.local_log_id',?)
                WHERE lease_id=?""", (log_id, lease_id))

    async def _deliver(self, payload):
        payload.pop("local_log_id", None)
        if self.is_draw_primary():
            result = self.store.settle_lease(**payload)
        else:
            try:
                result = await self._post_peer("settle-lease", payload)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 409:
                    raise
                await self.pull(quick=True, force=True)
                if not self.is_draw_primary():
                    raise
                result = self.store.settle_lease(**payload)
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            if "actual_cost" not in result:
                # A V2.4 writer charged the full original cost on success.
                row = conn.execute("SELECT cost FROM quota_grant_leases WHERE lease_id=?",
                                   (payload["lease_id"],)).fetchone()
                result["actual_cost"] = row[0] if row and result["state"] == "committed" else 0
            self.store._forget_lease(payload["lease_id"], result)
            pending = conn.execute("""DELETE FROM pending_settlements WHERE lease_id=?
                RETURNING json_extract(payload,'$.local_log_id')""", (payload["lease_id"],)).fetchone()
            if pending and pending[0]:
                conn.execute("UPDATE request_logs SET ticket_cost=? WHERE id=?", (result["actual_cost"], pending[0]))
        waiting = self._pending_reservations.pop(payload["lease_id"], None)
        if waiting is not None:
            waiting.apply_settlement(result)
        return result

    async def finish_request(self, res, commit, *, record_error=False, total_tokens=0):
        if res is None or res.committed or res.released:
            return
        payload = dict(lease_id=res.lease_id, state="committed" if commit else "released",
                       forwarded=res.forwarded_to_upstream, total_tokens=total_tokens, record_error=record_error)
        if not self.is_draw_primary():
            self._enqueue(payload)
        try:
            result = await self._deliver(payload)
        except (httpx.HTTPError, ValueError, PermissionError):
            self._pending_reservations[res.lease_id] = res
            self._enqueue(payload)
            return
        res.apply_settlement(result)
        return result

    async def retry_settlements(self):
        with closing(self.store._connect()) as conn:
            pending = conn.execute("SELECT payload FROM pending_settlements LIMIT 50").fetchall()
        for row in pending:
            try:
                await self._deliver(json.loads(row[0]))
            except (ValueError, PermissionError, httpx.HTTPError):
                break

    async def lease_rpc(self, endpoint, data, sender):
        if endpoint == "promote":
            if sender != self.designated_primary():
                raise PermissionError("not_primary")
            await self.promote()
            return {"ok": True}
        if endpoint == "fence-epoch":
            if sender != data["target"]:
                raise ValueError("Invalid target")
            if self.is_auth_primary() and self.is_draw_primary():
                self._install_epoch(sender, self.current_write_epoch+1, emergency=data.get("emergency") is True)
            elif not self.is_fenced or sender != self.designated_primary():
                raise PermissionError("not_primary")
            return dict(epoch=self.current_write_epoch, snapshot=self.snapshot())
        if endpoint == "replicate-lease":
            lease = data["lease"]
            if (self.is_draw_primary() or sender != self.designated_primary()
                    or lease["state"] != "reserved" or lease["write_epoch"] != self.current_write_epoch):
                raise PermissionError("not_primary")
            self.merge({"node_id": sender, "quota_grant_leases": [lease]})
            with closing(self.store._connect()) as conn:
                row = conn.execute("SELECT * FROM quota_grant_leases WHERE lease_id=?", (lease["lease_id"],)).fetchone()
                return {"ok": bool(row and dict(row) == lease)}
        if not self.is_draw_primary():
            raise PermissionError("not_primary")
        if endpoint == "settle-lease":
            if data["state"] not in ("committed", "released"):
                raise ValueError("Invalid terminal state")
            return self.store.settle_lease(**data)
        if endpoint == "reserve-lease":
            with closing(self.store._connect()) as conn:
                key = conn.execute("SELECT key_value FROM api_keys WHERE key_id=?", (data["key_id"],)).fetchone()
            decision = await self._reserve_primary(
                key[0] if key else "", data["model"], client_ua=data["client_ua"], client_ip=data["client_ip"],
                protocol=data["protocol"], _origin=(sender, data["origin_boot_seq"]), _lease_id=data["lease_id"],
                _budget=data["budget"], _junk=JunkCheckResult(**data["junk"]))
            return dict(asdict(decision), key_row=None, policy={})
        raise ValueError("Unknown endpoint")
