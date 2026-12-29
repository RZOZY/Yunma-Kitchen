"""Two-node lease transport. Never await a peer while holding the SQLite writer."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing, suppress
from dataclasses import asdict
from functools import cached_property
from weakref import WeakValueDictionary

import httpx
from starlette.concurrency import run_in_threadpool

from ._db.models import AccessDecision, QuotaReservation
from .lottery_engine import inspect_request_for_junk, JunkCheckResult
from .token_estimator import request_budget

logger = logging.getLogger(__name__)


async def await_settlement(task):
    """Delay caller cancellation until the owned task has reached a terminal state."""
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancelled = exc
    result = task.result()
    if cancelled is not None:
        raise cancelled
    return result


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

    @cached_property
    def _memory_pending(self) -> dict[str, dict]:
        return {}

    @cached_property
    def _pending_log_links(self) -> dict[str, int]:
        return {}

    def retain_unsettled(self, payload):
        # May run in a task's done callback. Never wait for the writer or touch disk.
        self._memory_pending.setdefault(payload["lease_id"], payload.copy())

    @cached_property
    def _settling(self) -> dict[str, set[asyncio.Event]]:
        return {}

    @staticmethod
    def _settling_key(api_key):
        raw = (api_key or "").strip()
        return raw if not raw or raw.startswith("sk-") else f"sk-{raw}"

    def begin_settlement(self, api_key):
        """Cover only the gap between exposing the response tail and finishing its lease."""
        key = self._settling_key(api_key)
        event = asyncio.Event()
        events = self._settling.setdefault(key, set())
        events.add(event)

        def complete():
            event.set()
            events.remove(event)
            if not events:
                del self._settling[key]

        return complete

    async def _wait_for_settlements(self, api_key):
        if events := self._settling.get(self._settling_key(api_key)):
            # One deadline for the whole snapshot. On timeout normal quota checks still apply.
            with suppress(TimeoutError):
                async with asyncio.timeout(2.5):
                    for event in tuple(events):
                        await event.wait()

    def _sidecar_path(self, lease_id):
        db = self.store.db_path
        return db.with_name(f"{db.name}.settle-{lease_id.encode().hex()}")

    def _sidecars(self):
        db = self.store.db_path
        prefix = db.name + ".settle-"
        # Do not treat an unreadable directory as an empty recovery queue.
        return {bytes.fromhex(p.name[len(prefix):]).decode(): p
                for p in db.parent.iterdir() if p.name.startswith(prefix)}

    def _save_sidecar(self, payload):
        # Independent of SQLite (including WAL and writer-lock failures).
        path = self._sidecar_path(payload["lease_id"])
        tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with tmp:
                tmp.write(json.dumps(payload).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(tmp.name)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def pending_lease_ids(self, conn=None):
        if conn is None:
            with closing(self.store._connect()) as conn:
                return self.pending_lease_ids(conn)
        # Sample in promotion order so a handoff cannot hide an intent.
        ids = set(self._memory_pending)
        ids.update(self._sidecars())
        ids.update(row[0] for row in conn.execute("SELECT lease_id FROM pending_settlements"))
        return ids

    def _recover_local_boot(self):
        self.store.freeze_prior_boot(self.config.node_id, self.node_boot_seq, exclude_ids=self.pending_lease_ids())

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
            self._recover_local_boot()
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
            released_old = []
            with closing(self.store._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                if emergency and not fenced and not received_fence:
                    # A standby can have replicated newer leases since its last local
                    # epoch installation. An offline takeover must not reuse their epoch.
                    latest = conn.execute("SELECT MAX(write_epoch) FROM admin_unlock_leases").fetchone()[0]
                    latest_lease = conn.execute("SELECT MAX(write_epoch) FROM quota_grant_leases").fetchone()[0]
                    epoch = max(epoch, (latest or 0) + 1, (latest_lease or 0) + 1)
                    conn.execute("""UPDATE quota_grants SET status='expired_cluster_failover',
                        audit_status='exempt_outage',updated_at=? WHERE status='active'""", (now,))
                    stored_pending = conn.execute(
                        "SELECT value FROM gateway_local WHERE key='peer_pending_lease_ids'"
                    ).fetchone()
                    peer_pending = set(getattr(self, "_peer_pending_lease_ids", None) or ())
                    if stored_pending:
                        peer_pending.update(json.loads(stored_pending[0]))
                    pending = self.pending_lease_ids(conn) | peer_pending
                    released_old = [row[0] for row in conn.execute(
                        """UPDATE quota_grant_leases SET state='released',actual_cost=0,cost=0,updated_at=?
                           WHERE state='reserved' AND write_epoch<? AND origin_node<>?
                             AND lease_id NOT IN (SELECT value FROM json_each(?))
                           RETURNING lease_id""",
                        (now, epoch, self.config.node_id, json.dumps(list(pending))),
                    ).fetchall()]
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
            for lid in released_old:
                self.store._forget_lease(lid, {"state": "released", "actual_cost": 0})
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
            self._recover_local_boot()
            return
        # The old primary fenced all writes before sampling its final snapshot.
        epoch = int(fence["epoch"])
        with self.store._lock:
            if epoch <= self.current_write_epoch:
                raise ValueError("过期的主站切换请求")
            self.merge(fence["snapshot"], fenced_epoch=None if emergency else epoch)
            self._install_epoch(self.config.node_id, epoch, emergency=emergency, received_fence=True)
        self._recover_local_boot()
        self._recover_remote_boot(fence["snapshot"])

    async def _replicate(self, res):
        with closing(self.store._connect()) as conn:
            lease = dict(conn.execute("SELECT * FROM quota_grant_leases WHERE lease_id=?", (res.lease_id,)).fetchone())
            grants = []
            if lease["natural_key"]:
                grant = conn.execute("""SELECT * FROM quota_grants WHERE pt_date=? AND window_idx=?
                    AND discord_id=? AND bucket_id=?""", lease["natural_key"].split("|", 3)).fetchone()
                if grant:
                    grants.append(dict(grant))
        payload = {"lease": lease}
        if grants:
            payload["quota_grants"] = grants
        try:
            ack = await self._post_peer("replicate-lease", payload)
            if not ack.get("ok"):
                raise ValueError("Lease replication rejected")
        except httpx.TransportError:
            # Only an isolated writer can continue. Emergency takeover invalidates all old balances.
            self.last_pull_error = "replication offline"
            if lease["origin_node"] != self.config.node_id:
                raise
        if not self.is_draw_primary() or res.write_epoch != self.current_write_epoch:
            raise PermissionError("not_primary")

    async def _reserve_primary(self, api_key, model, *, _waited=False, **kwargs):
        if not _waited:  # A peer's reserve-lease RPC enters here directly.
            await self._wait_for_settlements(api_key)
            if not self.is_draw_primary():  # The RPC role check preceded the wait.
                raise PermissionError("not_primary")
        decision = self.store.acquire_quota_slot(api_key, model, **kwargs)
        if decision.allowed and self.enabled:
            try:
                await self._replicate(decision.reservation)
            except BaseException:
                await self.finish_request(decision.reservation, False)
                raise
        return decision

    async def reserve_request(self, api_key, model, *, request_body=b"", protocol="openai",
                              client_ua=None, client_ip="", lease_id=None):
        await self._wait_for_settlements(api_key)
        args = dict(client_ua=client_ua, client_ip=client_ip, protocol=protocol)
        lease_id = lease_id or uuid.uuid4().hex
        local = self.is_draw_primary()
        rpc_sent = False
        try:
            if local:
                return await self._reserve_primary(api_key, model, _waited=True, request_body=request_body,
                                                   _lease_id=lease_id, **args)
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
            rpc_sent = True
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
            unsent = (isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                      or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500))
            if not local and rpc_sent and not unsent:
                worker = asyncio.create_task(
                    run_in_threadpool(
                        self._persist_intent,
                        dict(lease_id=lease_id, state="released", cancel_absent=True),
                    )
                )
                await await_settlement(worker)
            if isinstance(exc, asyncio.CancelledError):
                raise
            return AccessDecision(False, 503, "cluster_sync_degraded", "主站暂时无法确认额度，请稍后重试。")

    def _enqueue(self, payload):
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            conn.execute("PRAGMA busy_timeout=100")
            conn.execute("INSERT OR IGNORE INTO pending_settlements VALUES(?,?)",
                         (payload["lease_id"], json.dumps(payload)))

    def _persist_intent(self, payload) -> bool | None:
        """Return True for SQLite, False for a sidecar, or None for memory only."""
        # Keep the queue write and its fallback in the same worker so cancellation
        # cannot interrupt the handoff. A busy local writer also uses the sidecar.
        if self.store._lock.acquire(timeout=0.1):
            try:
                self._enqueue(payload)
                return True
            except (sqlite3.Error, OSError):
                pass
            finally:
                self.store._lock.release()
        try:
            self._save_sidecar(payload)
        except OSError:
            self.retain_unsettled(payload)
            logger.error("Settlement %s retained in memory only", payload["lease_id"])
            return None
        logger.warning("Settlement %s saved outside SQLite", payload["lease_id"])
        return False

    def link_pending_log(self, lease_id, log_id):
        # Repair the local request log when the deferred settlement succeeds.
        with self.store._lock:
            if lease_id in self._memory_pending:
                self._memory_pending[lease_id]["local_log_id"] = log_id
                return
            try:
                path = self._sidecar_path(lease_id)
                if path.exists():
                    payload = dict(json.loads(path.read_bytes()), local_log_id=log_id)
                    self._save_sidecar(payload)
                    return
                with closing(self.store._connect()) as conn, conn:
                    conn.execute("""UPDATE pending_settlements SET payload=json_set(payload,'$.local_log_id',?)
                        WHERE lease_id=?""", (log_id, lease_id))
            except (sqlite3.Error, OSError, ValueError, TypeError):
                # The intent is already queued. Keep its local repair link until acknowledgement.
                self._pending_log_links[lease_id] = log_id

    def _settle_local(self, payload):
        if not self.store._lock.acquire(timeout=0.1):
            raise sqlite3.OperationalError("Settlement writer busy")
        try:
            if self.is_draw_primary():
                direct = payload.pop("_direct", False)
                result = self.store.settle_lease(**payload)
                if direct and result is not None:
                    self._apply_pending(payload["lease_id"], result)
                return result
        finally:
            self.store._lock.release()

    def _apply_pending(self, lease_id, result):
        waiting = self._pending_reservations.pop(lease_id, None)
        if waiting is not None:
            waiting.apply_settlement(result)

    def _acknowledge(self, payload, result):
        lease_id = payload["lease_id"]
        with self.store._lock:
            now = time.time()
            with closing(self.store._connect()) as conn, conn:
                if "actual_cost" not in result:
                    # A V2.4 writer charged the full original cost on success.
                    row = conn.execute("SELECT cost FROM quota_grant_leases WHERE lease_id=?",
                                       (lease_id,)).fetchone()
                    result["actual_cost"] = row[0] if row and result["state"] == "committed" else 0
                state = result.get("state")
                if state in ("committed", "released"):
                    actual = int(result["actual_cost"])
                    cur = conn.execute(
                        """UPDATE quota_grant_leases
                           SET state=?, actual_cost=?, cost=?, updated_at=MAX(updated_at, ?)
                           WHERE lease_id=? AND state='reserved'""",
                        (state, actual, actual, now, lease_id),
                    )
                    if cur.rowcount == 0:
                        # Record a terminal marker so a delayed replicate-lease cannot resurrect it.
                        conn.execute(
                            """INSERT OR IGNORE INTO quota_grant_leases (lease_id,natural_key,bucket_id,
                               grant_gen,write_epoch,origin_node,origin_boot_seq,is_admin_lease,cost,
                               est_slots_bound,created_at,updated_at,state,actual_cost,reserve_cost)
                               VALUES(?,'','',0,?,?,?,1,?,0,?,?,?,?,0)""",
                            (lease_id, self.current_write_epoch, self.config.node_id,
                             self.node_boot_seq, actual, now, now, state, actual),
                        )
                pending = conn.execute("""DELETE FROM pending_settlements WHERE lease_id=?
                    RETURNING json_extract(payload,'$.local_log_id')""", (lease_id,)).fetchone()
                memory = self._memory_pending.get(lease_id, {})
                log_id = ((pending and pending[0]) or memory.get("local_log_id")
                          or self._pending_log_links.get(lease_id))
                if log_id:
                    conn.execute("UPDATE request_logs SET ticket_cost=? WHERE id=?", (result["actual_cost"], log_id))
            self._pending_log_links.pop(lease_id, None)
            self._memory_pending.pop(lease_id, None)
            self.store._forget_lease(lease_id, result)
            self._apply_pending(lease_id, result)

    async def _deliver(self, payload):
        direct = payload.get("_direct", False)
        payload.pop("local_log_id", None)
        result = await run_in_threadpool(self._settle_local, payload)
        if result is None:
            if direct:
                # Demoted before taking the writer lock. Queue before any remote delivery.
                return None
            try:
                result = await self._post_peer("settle-lease", payload)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 409:
                    raise
                await self.pull(quick=True, force=True)
                result = await run_in_threadpool(self._settle_local, payload)
                if result is None:
                    raise
        if not direct:
            # Replays (even on a newly promoted primary) must clear the queue and repair logs.
            await run_in_threadpool(self._acknowledge, payload, result)
        return result

    def settlement_intent(self, res, commit, record_error, total_tokens):
        self._pending_reservations[res.lease_id] = res
        return dict(lease_id=res.lease_id, state="committed" if commit else "released",
                    forwarded=res.forwarded_to_upstream, total_tokens=total_tokens, record_error=record_error)

    async def finish_request(self, res, commit, *, record_error=False, total_tokens=0):
        if res is None or res.committed or res.released:
            return
        payload = self.settlement_intent(res, commit, record_error, total_tokens)
        result = None
        try:
            # Probe the role only in the worker, under the bounded writer lock.
            result = await self._deliver(dict(payload, _direct=True))
        except (sqlite3.Error, TimeoutError, httpx.HTTPError, ValueError, PermissionError) as exc:
            logger.warning("Deferring settlement %s (%s)", res.lease_id, type(exc).__name__)
            return
        finally:
            # Also covers cancellation while waiting for a worker or the local writer.
            if result is None:
                worker = asyncio.create_task(run_in_threadpool(self._persist_intent, payload))
                in_sqlite = await await_settlement(worker)
        if result is not None or not in_sqlite:
            return result
        # Standby or demoted: only contact the peer after writing the intent.
        try:
            return await self._deliver(payload)
        except (sqlite3.Error, TimeoutError, httpx.HTTPError, ValueError, PermissionError) as exc:
            logger.warning("Settlement %s queued (%s)", res.lease_id, type(exc).__name__)

    def _load_pending(self, limit):
        for lease_id, payload in self._memory_pending.copy().items():
            # Serialize promotion with log linking until either durable write succeeds.
            with self.store._lock:
                if self._persist_intent(payload) is not None:
                    self._memory_pending.pop(lease_id, None)
        for lease_id, path in self._sidecars().items():
            with self.store._lock:
                try:
                    payload = json.loads(path.read_bytes())
                    if payload["lease_id"] != lease_id:
                        raise ValueError("Settlement ID mismatch")
                    self._enqueue(payload)
                    path.unlink()
                except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                    logger.warning("Settlement %s still on disk (%s)", lease_id, type(exc).__name__)
        with closing(self.store._connect()) as conn:
            if limit is None:
                # Startup and shutdown have their own scheduling and cancellation.
                pending = conn.execute("SELECT lease_id,payload FROM pending_settlements").fetchall()
            else:
                cursor = self._retry_cursor
                pending = conn.execute("""SELECT lease_id,payload FROM pending_settlements
                    WHERE lease_id>? ORDER BY lease_id LIMIT ?""", (cursor, limit)).fetchall()
                if cursor and len(pending) < limit:
                    pending.extend(conn.execute("""SELECT lease_id,payload FROM pending_settlements
                        WHERE lease_id<=? ORDER BY lease_id LIMIT ?""", (cursor, limit - len(pending))))
        return pending

    async def retry_settlements(self, *, limit=None):
        if self._retry_lock.locked():
            # The startup pass may still be working when the first ticker fires.
            return
        async with self._retry_lock:
            try:
                pending = await run_in_threadpool(self._load_pending, limit)
            except (sqlite3.Error, OSError) as exc:
                logger.warning("Settlement queue unavailable (%s)", type(exc).__name__)
                pending = []
            if self._memory_pending:
                # Include memory-only leases in the same round-robin budget, even if SQLite is down.
                rows = dict(pending)
                for lease_id, payload in self._memory_pending.copy().items():
                    rows.setdefault(lease_id, json.dumps(payload))
                pending = sorted(rows.items(), key=lambda row: (row[0] <= self._retry_cursor, row[0]))[:limit]
            for lease_id, payload in pending:
                if limit is not None:
                    # Advance on attempt, even if this RPC consumes the rest of the tick.
                    self._retry_cursor = lease_id
                try:
                    async with asyncio.timeout(2.5):
                        await self._deliver(json.loads(payload))
                except Exception as exc:
                    logger.warning("Settlement %s remains pending (%s)", lease_id, type(exc).__name__)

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
            snap = {"node_id": sender, "quota_grant_leases": [lease]}
            if data.get("quota_grants"):
                snap["quota_grants"] = data["quota_grants"]
            self.merge(snap)
            with closing(self.store._connect()) as conn:
                row = conn.execute("SELECT * FROM quota_grant_leases WHERE lease_id=?", (lease["lease_id"],)).fetchone()
                has_grant = True
                if lease["natural_key"]:
                    grant = conn.execute("""SELECT grant_gen FROM quota_grants WHERE pt_date=? AND window_idx=?
                        AND discord_id=? AND bucket_id=?""", lease["natural_key"].split("|", 3)).fetchone()
                    has_grant = bool(grant and grant["grant_gen"] >= lease["grant_gen"])
                return {"ok": bool(row and dict(row) == lease and has_grant)}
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
