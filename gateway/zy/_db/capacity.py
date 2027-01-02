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
NEON, HELIUM = "pg-gemini-4-neon", "pg-gemini-helium"
_MATRIX_FIELDS = ("settled_lease_ids", "shared_paid_non4c_lanes", "free_helium_lanes")


def _time_cap(lanes, seconds, tau=30):
    return max(lanes, db.math.ceil(seconds * lanes / tau)) if lanes > 0 else 0


def _watermarks(conn):
    return dict(conn.execute("SELECT origin_node,MAX(node_seq) FROM upstream_attempt_events GROUP BY 1"))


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
    sampled_at: float | None
    age: float | None
    block_reason: str
    settled: int
    u_snap: int
    u_net: int
    gross_slots: int
    lanes: int
    time_cap: int
    delta: int
    active_slots: int
    reserved_by_grant: db.Counter

    @property
    def remaining_slots(self):
        return max(0, self.gross_slots - self.active_slots)


class CapacityMixin:
    _synced_pool_version = None
    _matrix_flight = None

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

    def sync_upstream_pool_totals(self, pool_totals, *, now=None, pt_date=None, watermarks=None):
        # Legacy admin POSTs pass only pool_totals here, losing the matrix-wide
        # settlement and lane data. Once the live fetcher is registered, only
        # the coordinator can publish a sample. Offline imports still work.
        if self._matrix_refresher and watermarks is not None:
            if self._matrix_flight is None or self._matrix_flight.done():
                self.refresh_after_429()
            return self._load_cached_upstream_caps()
        return super().sync_upstream_pool_totals(pool_totals, now=now, pt_date=pt_date, watermarks=watermarks)

    async def refresh_upstream_matrix(self, *, sync_caps=True):
        if not self._matrix_refresher:
            return None
        if not sync_caps:
            return await self._matrix_refresher(sync_caps=False)
        # Periodic refresh, pre-draw sync and 429 notifications share the same
        # fetch and commit. Cancelling a waiter must not cancel the other callers.
        flight = self._matrix_flight
        if flight is None or flight.done():
            flight = self._matrix_flight = asyncio.create_task(self._sample_matrix())
        return await asyncio.shield(flight)

    async def _sample_matrix(self):
        sampled_at = time.time()
        w_pre = self.attempt_watermarks()
        # The route callback's writing mode would publish an incomplete sample.
        matrix = await self._matrix_refresher(sync_caps=False)
        if not isinstance(matrix, dict) or not isinstance(matrix.get("pool_totals"), dict):
            return matrix
        day = db.pt_date_key(sampled_at)
        if (matrix.get("pt_date") or day) != day or db.pt_date_key(time.time()) != day:
            return None
        metadata = {k: matrix[k] for k in _MATRIX_FIELDS if k in matrix}
        totals = with_account_tiers(matrix["pool_totals"], matrix.get("accounts"))
        enriched = {model: {**snap, **metadata} for model, snap in totals.items() if isinstance(snap, dict)}
        super().sync_upstream_pool_totals(enriched, now=sampled_at, pt_date=day, watermarks=w_pre)
        return matrix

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
            return _watermarks(conn)

    def save_matrix_snapshots(self, totals, *, now=None, pt_date=None, watermarks=None,
                              settled_lease_ids=None, shared_paid_non4c_lanes=None, free_helium_lanes=None):
        ts = time.time() if now is None else now
        day = db.pt_date_key(ts)
        if pt_date and pt_date != day:
            return
        metadata = dict(settled_lease_ids=settled_lease_ids, shared_paid_non4c_lanes=shared_paid_non4c_lanes,
                        free_helium_lanes=free_helium_lanes)
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            w_post = _watermarks(conn)
            marks = db._json_dumps(dict(w_pre=w_post if watermarks is None else watermarks, w_post=w_post))
            for model, snap in totals.items():
                if not isinstance(snap, dict):
                    continue
                bid = db.canonicalize_bucket_id(model)
                snap = {**snap, **{k: v for k, v in metadata.items() if v is not None}}
                settled = set(snap.get("settled_lease_ids") or ())
                snap["settled_lease_ids"] = sorted(settled)
                snap["_sampled_slots"] = sum(cost for lid, cost in conn.execute("""
                    SELECT lease_id,MAX(reserve_cost,est_slots_bound) FROM quota_grant_leases
                    WHERE state='reserved' AND bucket_id=? AND created_at<=?""", (bid, ts))
                    if lid not in settled)
                changed = conn.execute("""INSERT INTO matrix_snapshots VALUES(?,?,?,?,?)
                    ON CONFLICT(bucket_id) DO UPDATE SET pt_date=excluded.pt_date,
                    sampled_at=excluded.sampled_at,payload=excluded.payload,watermarks=excluded.watermarks
                    WHERE excluded.sampled_at>=sampled_at""",
                    (bid, day, ts, db._json_dumps(snap), marks)).rowcount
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
            "SELECT bucket_id,payload FROM matrix_snapshots WHERE pt_date=? AND sampled_at BETWEEN ? AND ?",
            (db.pt_date_key(ts), ts-300.0, ts)) if db._json_loads(payload, {}).get("all_daily_exhausted") is True}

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
        sampled_at = row["sampled_at"] if row else None
        age = ts - sampled_at if sampled_at is not None else None
        fresh = age is not None and row["pt_date"] == day and 0 <= age <= 300.0
        snap = db._json_loads(row["payload"], {}) if fresh else {}
        marks = db._json_loads(row["watermarks"], {}) if fresh else {}
        # Old rows have just one flat node -> sequence map.
        pre, post = marks.get("w_pre", marks), marks.get("w_post", marks)
        settled_ids = set(snap.get("settled_lease_ids") or ())
        delta = 0
        if fresh:
            for node, seq, slots, lid in conn.execute("""
                    SELECT origin_node,node_seq,slots_bound,lease_id FROM upstream_attempt_events
                    WHERE pt_date=? AND bucket_id=?""", (day, bid)):
                if seq <= pre.get(node, 0):
                    continue
                if (lid and lid not in settled_ids) or (not lid and seq > post.get(node, 0)):
                    delta += slots

        active_slots = 0
        costs = db.Counter()
        for lease in conn.execute("SELECT * FROM quota_grant_leases WHERE state='reserved' AND bucket_id=?", (bid,)):
            if lease["lease_id"] not in settled_ids:
                active_slots += max(lease["reserve_cost"], lease["est_slots_bound"])
            # The local grant stays frozen until its own terminal transition.
            costs[lease["natural_key"], lease["grant_gen"]] += lease["reserve_cost"]

        effective = int(snap.get("effective_remaining") or 0)
        sampled = int(snap.get("_sampled_slots") or 0)
        settled = int(snap.get("settled_effective_remaining", effective + sampled) or 0)
        remaining = int(snap.get("remaining", effective) or 0)
        u_snap = min(settled, sampled + min(effective, remaining))
        u_net = max(0, u_snap - delta)
        lanes = _available_lanes(bid, snap)
        seconds = db.next_pt_midnight_ts(ts) - ts
        time_cap = _time_cap(lanes, seconds, 90 if bid == CARBON else 30)
        gross = min(u_net, time_cap)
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
        return _PhysicalSupply(snap, sampled_at, age, reason, settled, u_snap, u_net, gross, lanes,
                               time_cap, delta, active_slots, costs)

    def _model_capacity(self, conn, bid, ts, draw_ts):
        supply = self._physical_supply(conn, bid, ts)
        snap, reason = supply.snapshot, supply.block_reason
        fresh = reason != "snapshot_unavailable"
        idle_tickets = manual = 0
        for grant in conn.execute(f"SELECT * FROM quota_grants WHERE bucket_id=? AND {self._ACTIVE_GRANT}",
                                  (bid, db.pt_date_key(ts), ts)):
            if draw_ts is not None and 0 < grant["expires_at"] <= draw_ts:
                continue
            frozen = supply.reserved_by_grant[self.grant_key(grant), grant["grant_gen"]]
            tickets = max(0, self.eff_limit(grant) - grant["used_valid"] - frozen)
            idle_tickets += tickets
            if grant["window_idx"] == 0:
                manual += tickets
        idle_slots = idle_tickets
        if idle_tickets and bid in GOVERNED:
            prefix = pool_prefix(bid)
            unit = db.THRESHOLDS[prefix + "_ticket_tokens"]
            bm = snapshot_benchmark(snap) or POOL_MIN_BM[prefix]
            idle_slots = max(idle_tickets, (idle_tickets * unit + bm - 1) // bm)
        committed = idle_slots + supply.active_slots
        raw = max(0, supply.gross_slots - committed)
        headroom = 0 if reason else raw
        effective = int(snap.get("effective_remaining") or 0)
        pct = round(100 * effective / max(1, int(snap.get("limit") or 0)), 1) if fresh else None
        exhausted = snap.get("all_daily_exhausted") is True
        if not fresh:
            health = "unknown"
        elif exhausted:
            health = "down"
        elif reason == "upstream_unavailable":
            health = "cooldown" if snap.get("cooling_accounts") else "down"
        else:
            health = "ok" if pct >= 20 else "busy"
            reason = "" if headroom else "insufficient_headroom"
        paid = max(0, int(snap.get("shared_paid_non4c_lanes") or 0))
        free = max(0, int(snap.get("free_helium_lanes") or 0))
        seconds = db.next_pt_midnight_ts(ts) - ts
        return dict(**_pool_axes(snap), available_lanes=supply.lanes, time_cap=supply.time_cap,
                    bottleneck_axis=snap.get("bottleneck_axis") or ("exhausted" if exhausted else None),
                    cooling_accounts=int(snap.get("cooling_accounts") or 0),
                    health=health, block_reason=reason, remaining=int(snap.get("remaining", effective) or 0),
                    effective_remaining=effective, settled_effective_remaining=supply.settled,
                    pool_remaining_pct=pct, snapshot_stale=not fresh, sampled_at=supply.sampled_at,
                    snapshot_age_sec=supply.age, all_daily_exhausted=exhausted,
                    next_reset_bjt_label=db.next_reset_bjt_hm(ts), outstanding_committed=committed,
                    idle_unspent_grants=idle_slots, idle_tickets=idle_tickets, idle_slots=idle_slots,
                    manual_active_included=manual, active_reserved_slots=supply.active_slots,
                    u_snap=supply.u_snap, delta_slots=supply.delta, u_net=supply.u_net, gross_slots=supply.gross_slots,
                    shared_paid_non4c_lanes=paid, free_helium_lanes=free, paid_shared_time_cap=_time_cap(paid, seconds),
                    free_helium_time_cap=_time_cap(free, seconds), shared_cap_applied=False,
                    raw_headroom=raw, headroom=headroom, physical_headroom=headroom)

    def _joint_capacity(self, conn, ts, draw_ts):
        neon = self._model_capacity(conn, NEON, ts, draw_ts)
        helium = self._model_capacity(conn, HELIUM, ts, draw_ts)
        # Both rows normally carry the same matrix-wide counts. Use the latest
        # fresh sample when only a subset of the models was refreshed.
        latest = max((neon, helium), key=lambda p: (not p["snapshot_stale"], p["sampled_at"] or 0))
        paid_cap = latest["paid_shared_time_cap"]
        free_cap = latest["free_helium_time_cap"]
        helium_committed = helium["outstanding_committed"]
        free_net = max(0, free_cap - helium_committed)
        paid_helium = max(0, helium_committed - free_cap)
        paid_net = max(0, paid_cap - neon["outstanding_committed"] - paid_helium)
        n_paid = neon["headroom"]
        h_free = min(helium["headroom"], free_net)
        h_paid = helium["headroom"] - h_free
        demand = n_paid + h_paid
        for pool, paid, free in ((neon, n_paid, 0), (helium, h_paid, h_free)):
            pool.update(shared_paid_non4c_lanes=latest["shared_paid_non4c_lanes"],
                        free_helium_lanes=latest["free_helium_lanes"],
                        paid_shared_time_cap=paid_cap, free_helium_time_cap=free_cap,
                        free_helium_net=free_net, paid_shared_net=paid_net)
            if demand > paid_net:
                headroom = free + paid * paid_net // demand
                pool.update(shared_cap_applied=True, headroom=headroom, physical_headroom=headroom)
                if not headroom and not pool["block_reason"]:
                    pool["block_reason"] = "insufficient_headroom"
        return {NEON: neon, HELIUM: helium}

    def pool_capacity(self, conn, bid, ts, safety_ratio=None, *, draw_ts=None):
        # Legacy callers pass a ratio. It never participates in admission or sizing.
        if not conn.in_transaction:
            with conn:
                conn.execute("BEGIN")
                return self.pool_capacity(conn, bid, ts, draw_ts=draw_ts)
        if bid in (NEON, HELIUM):
            return self._joint_capacity(conn, ts, draw_ts)[bid]
        return self._model_capacity(conn, bid, ts, draw_ts)
