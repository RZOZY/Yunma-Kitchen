"""Single-writer boot recovery and periodic maintenance for the gateway."""
from __future__ import annotations

import asyncio
import time
from contextlib import closing, suppress

from ._db.lottery_schedule import draw_deadline
from ._peer.merge_rules import RETENTION_SEC, _archive_shards, _TRANSIENT_TOMBSTONES
from .lease_rpc import LeaseRPC


class _LocalLeases(LeaseRPC):
    """Reuse the durable intent queue and gateway.lock without exposing the RPC interface."""

    enabled = False

    def __init__(self, store, root, config):
        self.store, self.root, self.config = store, root, config
        self._retry_lock = asyncio.Lock()
        self._retry_cursor = ""

    def is_draw_primary(self):
        return True

    def load_epoch(self):
        super().load_epoch()
        self.is_fenced = False
        self.store.public_base_url = self.store.get_setting("public_base_url", "")

    def _recover_local_boot(self):
        # start_boot holds the exclusive gateway lock. Protect all three intent queues,
        # even when a restored reservation still names a different host.
        self.store.freeze_prior_boot(self.config.node_id, self.node_boot_seq,
                                     exclude_ids=self.pending_lease_ids(), include_foreign=True)


class LocalRuntime:
    enabled = False
    mode = "standalone"
    tunnel_state = "active"

    # Only local lease operations are part of the gateway interface.
    _LEASE_API = frozenset({
        "start_boot", "close_boot", "load_epoch", "node_boot_seq", "current_write_epoch",
        "is_fenced", "pending_lease_ids", "reserve_request", "begin_settlement", "finish_request",
        "settlement_intent", "retain_unsettled", "link_pending_log", "_memory_pending", "_sidecars",
        "_boot_lock", "_enqueue", "_save_sidecar", "_sidecar_path",
    })

    def __init__(self, store, root, config):
        self.store, self.root, self.config = store, root, config
        self._leases = _LocalLeases(store, root, config)
        self.local_services = {}
        self._next_prune = 0.0
        self._next_draw_refresh = {}

    def __getattr__(self, name):
        if name in self._LEASE_API:
            return getattr(self._leases, name)
        raise AttributeError(name)

    def is_draw_primary(self):
        return True

    def is_auth_primary(self):
        return True

    def designated_primary(self):
        return self.config.node_id

    async def retry_settlements(self, *, limit=None):
        await self._leases.retry_settlements(limit=limit)

    def prune_terminal_tables(self, now=None):
        from .db import pt_date_key

        ts = time.time() if now is None else now
        cutoff = ts - RETENTION_SEC
        with self.store._lock, closing(self.store._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            # Archive redundant counters, never the underlying grant or lease ledger.
            _archive_shards(conn, pt_date_key(cutoff), ts)
            conn.execute("DELETE FROM peer_tombstones WHERE entity_type IN (?,?) AND deleted_at<?",
                         (*_TRANSIENT_TOMBSTONES, cutoff))
            conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (ts,))
            self.store._prune_admin_unlock_leases_locked(conn, ts)

    async def tick(self, now=None):
        ts = time.time() if now is None else now
        with suppress(TimeoutError):
            async with asyncio.timeout(3):
                await self.retry_settlements(limit=32)
        await asyncio.to_thread(self.store.refund_orphaned_locked_leases, now=ts)
        if ts >= self._next_prune:
            await asyncio.to_thread(self.prune_terminal_tables, ts)
            self._next_prune = ts + 3600

        # The gateway ticks every five seconds. Never hold a transaction or
        # the store lock across a network call, or sleep inside a draw.
        with closing(self.store._connect()) as conn:
            ends = {r[0] for r in conn.execute("""SELECT DISTINCT end_ts FROM lottery_windows
                WHERE status IN ('pending','awaiting_snapshot') AND end_ts<=?""", (ts,))}
        pending = {end for end in ends if ts < draw_deadline(end)}
        due = any(ts >= self._next_draw_refresh.get(end, 0) for end in pending)
        self._next_draw_refresh = {end: ts + 10 if due else self._next_draw_refresh[end] for end in pending}
        if due:
            await self.store.refresh_draw_snapshot()
        # Use the post-refresh clock so sampled_at cannot be newer than settlement.
        return self.store.tick_lottery_and_audits(now=now, peer_ready=bool(due))
