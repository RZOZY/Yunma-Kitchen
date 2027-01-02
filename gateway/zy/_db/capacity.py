"""Matrix samples and physical capacity, evaluated in the draw transaction."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

from .. import db
from ..token_estimator import CARBON, GOVERNED, POOL_MIN_BM, pool_prefix, snapshot_benchmark

_CAPACITY_TIERS = {"pro": "pro", "ultra": "ultra", "ultra_20x": "ultra"}


def pool_version_advanced(store, headers):
    """Track the latest observation and rearm unsynced versions after worker failure."""
    key = "X-AiStudio-Pool-State-Version"
    raw = headers.get(key) or headers.get(key.lower())
    if not isinstance(raw, str):
        return False
    match = re.fullmatch(r"(?:([^:,\s]+):)?([0-9]+)", raw.strip())
    if not match:
        return False
    epoch = match[1] or ""
    try:
        version = int(match[2])
    except ValueError:  # Excessively long integer header.
        return False
    previous = getattr(store, "_pool_state_version", None)
    if isinstance(previous, tuple) and previous[0] == epoch and previous[1] >= version:
        worker = getattr(store, "_matrix_task", None)
        return (previous[1] == version and worker is not None and worker.done()
                and previous != getattr(store, "_synced_pool_version", None))
    store._pool_state_version = (epoch, version)
    return True


def _capacity_tier(label):
    return _CAPACITY_TIERS.get(str(label).strip().lower(), "free")


def _tier_counts(tiers):
    counts = db.Counter()
    for label, count in tiers.items():
        counts[_capacity_tier(label)] += max(0, int(count or 0))
    return dict(counts)


def with_account_tiers(totals, accounts):
    """Normalize reported capacity tiers or recover the split from eligible account cells."""
    enriched = dict(totals)
    for model, snap in totals.items():
        bid = db.canonicalize_bucket_id(model)
        if bid not in GOVERNED or not isinstance(snap, dict):
            continue
        tiers = snap.get("available_accounts_by_tier")
        if isinstance(tiers, dict) and tiers:
            enriched[model] = dict(snap, available_accounts_by_tier=_tier_counts(tiers))
            continue
        if not accounts or any(k in snap for k in ("available_lanes", "available_ultra_accounts",
                                                    "available_pro_accounts", "available_free_accounts")):
            continue
        counts = db.Counter()
        exhausted = 0
        for account in accounts:
            if not isinstance(account, dict) or not account.get("enabled", True) or account.get("session_expired"):
                continue
            tier = _capacity_tier(account.get("tier"))
            if bid == CARBON and tier != "ultra":
                continue
            if tier == "free" and bid != "pg-gemini-helium":
                continue
            models = account.get("models") or account.get("quotas") or {}
            entry = None
            if isinstance(models, dict):
                entry = models.get(model, models.get(bid, models.get(bid.removeprefix("pg-"))))
            if account.get("cooldown_remaining") or account.get("restricted_remaining"):
                continue
            if isinstance(entry, dict):
                if entry.get("eligible") is False or entry.get("supported") is False or entry.get("cooldown_remaining"):
                    continue
                limit = int(entry.get("token_limit") or 0)
                tokens = entry.get("tokens_remaining", limit - int(entry.get("tokens_used") or 0))
                if entry.get("remaining") == 0 or (limit > 0 and int(tokens or 0) <= 0):
                    exhausted += 1
                    continue
                if entry.get("available") is False:
                    continue
            counts[tier] += 1
        # Older snapshots counted healthy but spent accounts. Only correct a discrepancy
        # explained by those cells, without guessing which tiers a partial matrix omitted.
        available = sum(counts.values())
        reported = snap.get("available_accounts")
        if reported is not None and available <= int(reported) <= available + exhausted:
            enriched[model] = dict(snap, available_accounts=available, available_accounts_by_tier=dict(counts))
    return enriched


def _available_lanes(bid, snap):
    # Prefer the model-specific lane count from the scheduler, including an explicit zero.
    if "available_lanes" in snap:
        return max(0, int(snap["available_lanes"] or 0))
    available = max(0, int(snap.get("available_accounts", snap.get("eligible_accounts")) or 0))
    tiers = _tier_counts(snap.get("available_accounts_by_tier") or {})
    ultra = snap.get("available_ultra_accounts", tiers.get("ultra"))
    pro = snap.get("available_pro_accounts", tiers.get("pro"))
    free = snap.get("available_free_accounts", tiers.get("free"))
    if ultra is None and pro is None and free is None:
        # Older aggregate-only matrices cannot guarantee a third lane per account.
        return available if bid == CARBON else 2 * available
    ultra = min(available, max(0, int(ultra or 0)))
    if bid == CARBON:
        # Only the first lane on each healthy Ultra is guaranteed.
        return ultra
    pro = min(available - ultra, max(0, int(pro or 0)))
    free = min(available - ultra - pro, max(0, int(free or 0))) if bid == "pg-gemini-helium" else 0
    return (free + pro) * 3 + ultra * 2


def _pool_axes(snap):
    limit = max(0, int(snap.get("limit") or 0))
    remaining = max(0, int(snap.get("remaining") or 0))
    token_limit = max(0, int(snap.get("token_limit") or 0))
    tokens_left = max(0, int(snap.get("tokens_remaining", token_limit - int(snap.get("tokens_used") or 0)) or 0))
    available = int(snap.get("available_accounts") or 0)
    return dict(limit=limit, used=max(0, int(snap.get("used", limit - remaining) or 0)),
                req_remaining_pct=round(100 * remaining / limit, 1) if limit else None,
                token_limit=token_limit, tokens_used=max(0, int(snap.get("tokens_used", token_limit - tokens_left) or 0)),
                tokens_remaining=tokens_left,
                token_remaining_pct=round(100 * tokens_left / token_limit, 1) if token_limit else None,
                available_accounts=available, eligible_accounts=int(snap.get("eligible_accounts", available) or 0))


@dataclass(frozen=True)
class _PhysicalSupply:
    snapshot: dict
    age: float
    block_reason: str
    gross_slots: int
    lanes: int
    time_cap: int | None
    delta: int
    active_slots: int
    reserved_by_grant: db.Counter

    @property
    def remaining_slots(self):
        return max(0, self.gross_slots - self.active_slots)


class CapacityMixin:
    _synced_pool_version = None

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

    def set_matrix_refresher(self, refresher):
        self._matrix_refresher = refresher

    async def refresh_upstream_matrix(self, *, sync_caps=True):
        if self._matrix_refresher:
            return await self._matrix_refresher(sync_caps=sync_caps)

    def refresh_after_429(self):
        """Coalesce 429s and pool changes without losing the last notification."""
        if self._matrix_task is not None and not self._matrix_task.done():
            self._matrix_refresh_pending = True
            return
        self._matrix_refresh_pending = False
        self._matrix_task = asyncio.create_task(self._run_matrix_refreshes())

    async def _run_matrix_refreshes(self):
        failures = 0
        while True:
            # Space attempts from their start, including any time already spent sampling.
            interval = 5 * max(1, failures)
            delay = self._last_429_refresh + interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if delay > 0 or failures:
                # This sample covers notifications received during the wait or failed attempt.
                self._matrix_refresh_pending = False
            self._last_429_refresh = time.monotonic()
            target = getattr(self, "_pool_state_version", None)
            try:
                await self.refresh_upstream_matrix(sync_caps=True)
            except Exception:
                logging.getLogger(__name__).exception("Upstream matrix refresh failed")
                self._matrix_refresh_pending = True
                failures += 1
                if failures > 3:
                    return
                continue
            self._synced_pool_version = target
            failures = 0
            if not self._matrix_refresh_pending:
                return
            self._matrix_refresh_pending = False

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
            # Only leases already present when sampling can overlap upstream reservations.
            sampled = dict(conn.execute("""SELECT bucket_id,SUM(MAX(reserve_cost,est_slots_bound))
                FROM quota_grant_leases WHERE state='reserved' AND created_at<=? GROUP BY bucket_id""", (ts,)))
            for model, snap in totals.items():
                if not isinstance(snap, dict):
                    continue
                bid = db.canonicalize_bucket_id(model)
                snap = dict(snap, _sampled_slots=sampled.get(bid, 0))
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
        effective = int(snap.get("effective_remaining") or 0)
        # Reconstruct the gross budget once. A lease created after the snapshot
        # must consume capacity even when settled is much higher than effective.
        sampled = int(snap.get("_sampled_slots") or 0)
        settled = int(snap.get("settled_effective_remaining", effective + sampled) or 0)
        gross = min(settled, sampled + min(effective, int(snap.get("remaining", effective) or 0))) - delta
        lanes, time_cap = 0, None
        if bid in GOVERNED:
            lanes = _available_lanes(bid, snap)
            tau = 90 if bid == CARBON else 30
            seconds = max(0, db.next_pt_midnight_ts(ts) - ts)
            time_cap = max(lanes, db.math.ceil(seconds * lanes / tau))
            gross = min(gross, time_cap)
        if not fresh:
            reason = "snapshot_unavailable"
        elif snap.get("all_daily_exhausted") is True:
            reason = "upstream_daily_exhausted"
        elif any(int(snap.get(k, settled) or 0) <= 0
                 for k in ("available_accounts", "remaining", "effective_remaining")):
            reason = "upstream_unavailable"
        elif gross <= active_slots:
            reason = "insufficient_headroom"
        else:
            reason = ""
        return _PhysicalSupply(snap, age, reason, max(0, gross), lanes, time_cap, delta, active_slots, costs)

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
            unit = db.THRESHOLDS[key]
            bm = snapshot_benchmark(snap) or POOL_MIN_BM[prefix]
            idle = max(idle, (idle * unit + bm - 1) // bm)
        remaining = int(snap.get("remaining") or 0)
        effective = int(snap.get("effective_remaining") or 0)
        settled = int(snap.get("settled_effective_remaining", effective) or 0)
        exhausted = snap.get("all_daily_exhausted") is True

        b_row = conn.execute("SELECT daily_pool_override FROM model_buckets WHERE id=?", (bid,)).fetchone()
        ov = int(b_row["daily_pool_override"]) if b_row and b_row["daily_pool_override"] is not None else -1
        # Apply safety to gross capacity, then account for each commitment exactly once.
        headroom = max(0, int(supply.gross_slots * safety) - idle - active_slots) if not reason else 0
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
        return dict(**_pool_axes(snap), available_lanes=supply.lanes, time_cap=supply.time_cap,
                    health=health, block_reason=reason, remaining=remaining, effective_remaining=effective,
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
