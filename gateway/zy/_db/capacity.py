"""Matrix samples and physical capacity, evaluated in the draw transaction."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from .. import db
from ..token_estimator import GOVERNED, POOL_MIN_BM, pool_prefix, snapshot_benchmark


@dataclass(frozen=True)
class _PhysicalSupply:
    snapshot: dict
    age: float
    block_reason: str
    live: int
    delta: int
    active_slots: int
    reserved_by_grant: db.Counter


class CapacityMixin:
    def _transition_locked(self, conn, lease_id, state, **kwargs):
        # Wrap LeaseMixin inside its write transaction, including releases (zero debit).
        lease = conn.execute("""SELECT natural_key, grant_gen FROM quota_grant_leases
            WHERE lease_id=? AND state='reserved' AND is_admin_lease=0""", (lease_id,)).fetchone()
        result = super()._transition_locked(conn, lease_id, state, **kwargs)
        if lease:
            grant = conn.execute("""SELECT * FROM quota_grants WHERE pt_date=? AND window_idx=?
                AND discord_id=? AND bucket_id=? AND grant_gen=? AND status='expired_reclaimed'""",
                (*lease["natural_key"].split("|", 3), lease["grant_gen"])).fetchone()
            if grant:
                self._reclaim_and_audit_due_grants_locked(conn, time.time(), terminal_grant=grant)
        return result

    def pool_min_benchmarks(self, conn=None):
        """Use the smallest positive snapshot per ticket pool, even above the shipped defaults."""
        if conn is None:
            with db.closing(self._connect()) as reader:
                return self.pool_min_benchmarks(reader)
        observed = {}
        for bid, payload in conn.execute("SELECT bucket_id,payload FROM matrix_snapshots"):
            if bid not in GOVERNED:
                continue
            bm = snapshot_benchmark(db._json_loads(payload, {}))
            if not bm:
                continue
            prefix = pool_prefix(bid)
            observed[prefix] = min(observed.get(prefix, bm), bm)
        return {**POOL_MIN_BM, **observed}

    def set_settings(self, updates):
        # Normalize legacy names before AdminSettingsMixin validates in its write transaction.
        updates = dict(updates)
        for prefix in POOL_MIN_BM:
            legacy = prefix + "_tier1_max"
            if legacy in updates:
                updates.setdefault(prefix + "_ticket_tokens", updates[legacy])
        return super().set_settings(updates)

    def set_matrix_refresher(self, refresher):
        self._matrix_refresher = refresher

    async def refresh_upstream_matrix(self, *, sync_caps=True):
        if self._matrix_refresher:
            return await self._matrix_refresher(sync_caps=sync_caps)

    def refresh_after_429(self):
        now = time.monotonic()
        if now - self._last_429_refresh >= 5:
            self._last_429_refresh = now
            self._matrix_task = asyncio.create_task(self.refresh_upstream_matrix(sync_caps=True))

    def attempt_watermarks(self):
        with db.closing(self._connect()) as conn:
            return dict(conn.execute("SELECT origin_node,MAX(node_seq) FROM upstream_attempt_events GROUP BY 1"))

    def save_matrix_snapshots(self, totals, *, now=None, pt_date=None, watermarks=None):
        ts = time.time() if now is None else now
        day = db.pt_date_key(ts)
        if pt_date and pt_date != day:
            return
        if watermarks is None:
            watermarks = self.attempt_watermarks()
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            for model, snap in totals.items():
                if not isinstance(snap, dict):
                    continue
                bid = db.canonicalize_bucket_id(model)
                changed = conn.execute("""INSERT INTO matrix_snapshots VALUES(?,?,?,?,?)
                    ON CONFLICT(bucket_id) DO UPDATE SET pt_date=excluded.pt_date,
                    sampled_at=excluded.sampled_at,payload=excluded.payload,watermarks=excluded.watermarks
                    WHERE excluded.sampled_at>=sampled_at""",
                    (bid, day, ts, db._json_dumps(snap), db._json_dumps(watermarks))).rowcount
                if changed and snap.get("all_daily_exhausted") is True:
                    self._expire_exhausted_locked(conn, bid, day, ts)

    @staticmethod
    def _expire_exhausted_locked(conn, bid, day, ts):
        # A grant spanning the PT reset is paused, then becomes spendable again.
        conn.execute("""UPDATE quota_grants SET
            status=CASE WHEN (expires_at>0 AND expires_at<=?) OR (expires_at<=0 AND pt_date=?)
                        THEN 'expired_upstream_exhausted' ELSE status END,
            audit_status=CASE WHEN window_idx<=0 THEN 'exempt_manual' ELSE 'exempt_upstream_exhausted' END,
            updated_at=? WHERE bucket_id=? AND status='active'""",
            (db.next_pt_midnight_ts(ts), day, ts, bid))

    @staticmethod
    def exhausted_buckets(conn, ts):
        return {bid for bid, payload in conn.execute(
            "SELECT bucket_id,payload FROM matrix_snapshots WHERE pt_date=? AND sampled_at<=?",
            (db.pt_date_key(ts), ts)) if db._json_loads(payload, {}).get("all_daily_exhausted") is True}

    def active_grants(self, conn, ts, did=None, *, include_paused=False, draw_ts=None):
        where, params = self._ACTIVE_GRANT, [db.pt_date_key(ts), ts]
        if draw_ts is not None:
            where += " AND (expires_at<=0 OR expires_at>?)"
            params.append(draw_ts)
        if did is not None:
            where += " AND discord_id=?"
            params.append(did)
        paused = set() if include_paused else self.exhausted_buckets(conn, ts)
        params.append(db.next_pt_midnight_ts(ts))
        return [r for r in conn.execute(f"""SELECT * FROM quota_grants WHERE {where}
                ORDER BY CASE WHEN expires_at>0 THEN expires_at ELSE ? END, id ASC""", params)
                if r["bucket_id"] not in paused]

    def _physical_supply(self, conn, bid, ts):
        day = db.pt_date_key(ts)
        row = conn.execute("SELECT * FROM matrix_snapshots WHERE bucket_id=?", (bid,)).fetchone()
        age = ts-row["sampled_at"] if row else db.math.inf
        fresh = bool(row and row["pt_date"] == day and 0 <= age <= 300)
        snap = db._json_loads(row["payload"], {}) if fresh else {}
        marks = db._json_loads(row["watermarks"], {}) if fresh else {}
        delta = sum(slots for node, seq, slots in conn.execute("""SELECT origin_node,node_seq,slots_bound
            FROM upstream_attempt_events WHERE pt_date=? AND bucket_id=?""", (day, bid))
            if seq > marks.get(node, 0))
        active_slots = 0
        costs = db.Counter()
        for lease in conn.execute("SELECT * FROM quota_grant_leases WHERE state='reserved' AND bucket_id=?", (bid,)):
            active_slots += max(lease["reserve_cost"], lease["est_slots_bound"])
            costs[lease["natural_key"], lease["grant_gen"]] += lease["reserve_cost"]
        settled = int(snap.get("settled_effective_remaining") or 0)
        live = max(0, settled-delta)
        if not fresh:
            reason = "snapshot_unavailable"
        elif snap.get("all_daily_exhausted") is True:
            reason = "upstream_daily_exhausted"
        elif any(int(snap.get(k, settled) or 0) <= 0
                 for k in ("available_accounts", "remaining", "effective_remaining")):
            reason = "upstream_unavailable"
        elif live <= active_slots:
            reason = "insufficient_headroom"
        else:
            reason = ""
        return _PhysicalSupply(snap, age, reason, live, delta, active_slots, costs)

    def pool_capacity(self, conn, bid, ts, safety_ratio, *, draw_ts=None):
        supply = self._physical_supply(conn, bid, ts)
        snap, age, reason = supply.snapshot, supply.age, supply.block_reason
        active_slots, costs = supply.active_slots, supply.reserved_by_grant
        fresh = reason != "snapshot_unavailable"
        peer_stale = self.peer.enabled and (self.peer.last_pull_error or time.time()-self.peer.last_pull_ok_at > 30)
        safety = min(safety_ratio, 0.85) if age > 5 or peer_stale else safety_ratio
        idle = sum(max(0, self.eff_limit(g)-g["used_valid"]-costs[self.grant_key(g), g["grant_gen"]])
                   for g in conn.execute(f"SELECT * FROM quota_grants WHERE bucket_id=? AND {self._ACTIVE_GRANT}",
                                         (bid, db.pt_date_key(ts), ts))
                   if draw_ts is None or g["expires_at"] <= 0 or g["expires_at"] > draw_ts)
        if idle and bid in GOVERNED:
            prefix = pool_prefix(bid)
            key = prefix + "_ticket_tokens"
            row = conn.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()
            unit = int(row[0]) if row else db.THRESHOLDS[key]
            bm = self.pool_min_benchmarks(conn)[prefix]
            idle = max(idle, (idle * unit + bm - 1) // bm)
        remaining = int(snap.get("remaining") or 0)
        effective = int(snap.get("effective_remaining") or 0)
        settled = int(snap.get("settled_effective_remaining") or 0)
        exhausted = snap.get("all_daily_exhausted") is True

        b_row = conn.execute("SELECT daily_pool_override FROM model_buckets WHERE id=?", (bid,)).fetchone()
        ov = int(b_row["daily_pool_override"]) if b_row and b_row["daily_pool_override"] is not None else -1
        headroom = max(0, int(supply.live*safety)-idle-active_slots) if not reason else 0
        if ov >= 0:
            headroom = min(headroom, max(0, int(ov * safety) - idle - active_slots))
        pct = round(100*effective / max(1, int(snap.get("limit") or 0)), 1) if fresh else None
        if not fresh:
            health = "unknown"
        elif exhausted:
            health = "down"
        elif reason == "upstream_unavailable":
            health = "cooldown" if snap.get("cooling_accounts") else "down"
        else:
            health = "ok" if pct >= 20 else "busy"
            reason = "" if headroom else "insufficient_headroom"
        return dict(health=health, block_reason=reason, remaining=remaining, effective_remaining=effective,
                    settled_effective_remaining=settled, pool_remaining_pct=pct, snapshot_stale=age > 5 or not fresh,
                    all_daily_exhausted=exhausted, next_reset_bjt_label=db.next_reset_bjt_hm(ts),
                    outstanding_committed=idle+active_slots, idle_unspent_grants=idle,
                    active_reserved_slots=active_slots, delta_slots=supply.delta, physical_headroom=headroom)

    def portal_pool_status(self):
        ts, safety = time.time(), self.get_lottery_config()["pool_safety_ratio"]
        with db.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            return [dict(id=b["id"], display_name=b["display_name"], default_daily_limit=b["default_daily_limit"],
                         **self.pool_capacity(conn, b["id"], ts, safety))
                    for b in self.list_buckets() if b.get("enabled", True)]
