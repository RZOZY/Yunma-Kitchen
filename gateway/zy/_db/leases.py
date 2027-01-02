"""Durable reservations. Only the unfenced writer changes terminal state."""
from __future__ import annotations

import hashlib
import json

from .. import db
from ..token_estimator import GOVERNED, POOL_MIN_BM, pool_prefix, slots_bound, snapshot_benchmark, ticket_count


class LeaseMixin:
    def _prune_terminal_leases_locked(self, conn, cutoff_ts, now, peer_pending):
        # Publish the replay boundary in the same transaction as the deletions.
        pending = peer_pending | self.peer.pending_lease_ids(conn)
        conn.execute("""DELETE FROM quota_grant_leases
            WHERE state IN ('committed','released') AND updated_at<? AND created_at<?
              AND lease_id NOT IN (SELECT value FROM json_each(?))""",
                     (cutoff_ts, cutoff_ts, json.dumps(list(pending))))
        conn.execute("""INSERT INTO system_settings(key,value,updated_at)
            VALUES('lease_retention_cutoff_ts',?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
            WHERE CAST(system_settings.value AS REAL)<?""", (str(cutoff_ts), now, cutoff_ts))

    @staticmethod
    def grant_key(row):
        return "|".join(str(row[k]) for k in ("pt_date", "window_idx", "discord_id", "bucket_id"))

    @staticmethod
    def eff_limit(row):
        return max(0, row["granted_quota"] - row["returned_quota"] - row["reclaimed_quota"]
                   - row["orphaned_locked_quota"])

    def has_grant_inflight(self, gid: int, *, conn=None) -> bool:
        with self._lock:
            if conn is None:
                with db.closing(self._connect()) as c:
                    return self.has_grant_inflight(gid, conn=c)
            if any(g == gid and cost > 0 for (g, _), cost in self._inflight_grants_by_gen.items()):
                return True
            grant = conn.execute("SELECT * FROM quota_grants WHERE id=?", (gid,)).fetchone()
            return bool(grant and conn.execute("""SELECT 1 FROM quota_grant_leases
                WHERE natural_key=? AND state='reserved' LIMIT 1""", (self.grant_key(grant),)).fetchone())

    def _get_gen_inflight_cost_locked(self, conn, gid, natural_key, cur_gen):
        cost = conn.execute("""SELECT COALESCE(SUM(reserve_cost),0) FROM quota_grant_leases
            WHERE natural_key=? AND grant_gen=? AND state='reserved'""", (natural_key, cur_gen)).fetchone()[0]
        return max(cost, self._inflight_grants_by_gen.get((gid, cur_gen), 0))

    @staticmethod
    def _lease_bound(bucket_id, snapshot, tokens):
        benchmark = snapshot_benchmark(snapshot)
        if not benchmark and bucket_id in GOVERNED:
            benchmark = POOL_MIN_BM[pool_prefix(bucket_id)]
        return benchmark, slots_bound(tokens, benchmark)

    def _reserve_locked(self, conn, res, ts, grant, origin, benchmark, est_slots_bound):
        admin = grant is None
        node, boot = origin or (self.peer.config.node_id, self.peer.node_boot_seq)
        natural = "" if admin else self.grant_key(grant)
        try:
            conn.execute("""INSERT INTO quota_grant_leases (lease_id,natural_key,bucket_id,grant_gen,
                write_epoch,origin_node,origin_boot_seq,is_admin_lease,cost,est_slots_bound,created_at,
                updated_at,state,pt_date,subject_id,key_id,benchmark,reserve_cost,unit_tokens)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'reserved',?,?,?,?,?,?)""",
                (res.lease_id, natural, res.bucket_id, res.grant_gen, res.write_epoch,
                 node, boot, int(admin), res.reserve_cost, est_slots_bound, ts, ts, res.pt_date,
                 res.subject_id, res.key_id, benchmark, res.reserve_cost, res.unit_tokens))
        except db.sqlite3.IntegrityError as exc:
            raise ValueError("Lease already cancelled") from exc
        conn.commit()
        self._live_reservations[res.lease_id] = res
        if not admin:
            self._inflight_grants_by_gen[res.grant_id, res.grant_gen] += res.reserve_cost
        self._inflight[res.subject_id, res.pt_date, res.bucket_id] += 1
        self._inflight_total[res.subject_id, res.pt_date] += 1
        self._inflight_lifetime[res.key_row_id] += 1

    def _grant_terminal_locked(self, conn, lease, state, now, total_tokens):
        natural, reserved = lease["natural_key"], lease["reserve_cost"]
        g = conn.execute("""SELECT * FROM quota_grants WHERE pt_date=? AND window_idx=?
            AND discord_id=? AND bucket_id=?""", natural.split("|", 3)).fetchone()
        if not g or g["grant_gen"] < lease["grant_gen"]:
            raise ValueError("Grant generation missing")
        old = g["grant_gen"] > lease["grant_gen"]
        locked = state == "orphaned_locked"
        debit = 0
        if not locked:
            uncapped = (ticket_count(total_tokens, lease["unit_tokens"])
                        if lease["bucket_id"] in GOVERNED else reserved)
            ceiling = reserved
            if not old and uncapped > reserved:
                # The current lease has already left 'reserved' inside this transaction.
                other = conn.execute("""SELECT COALESCE(SUM(reserve_cost),0) FROM quota_grant_leases
                    WHERE natural_key=? AND grant_gen=? AND state='reserved'""",
                    (natural, lease["grant_gen"])).fetchone()[0]
                ceiling = max(reserved, self.eff_limit(g) - g["used_valid"] - other)
            debit = min(uncapped, ceiling)
        cost = reserved if locked else debit
        # Late settlement must leave the replacement generation's balance untouched.
        credit = cost if old else 0
        refund = cost if not old and (g["status"] in ("released", "returned")
                                      or g["status"].startswith("revoked_")) else 0
        conn.execute("""UPDATE quota_grants SET used_valid=used_valid+?, calls_valid=calls_valid+?,
            granted_quota=granted_quota+?, gen_used_offset=gen_used_offset+?,
            orphaned_locked_quota=orphaned_locked_quota+?,
            returned_quota=MAX(0,returned_quota-?), returned_eligible=MAX(0,returned_eligible-?),
            status=CASE WHEN status='active' AND used_valid+?>=granted_quota+?-returned_quota-reclaimed_quota-orphaned_locked_quota
                THEN 'exhausted' ELSE status END, updated_at=? WHERE id=?""",
            (debit, int(not locked), credit, debit if old else 0, cost-debit,
             refund, refund, cost, credit, now, g["id"]))
        if debit:
            self.peer.bump(conn, "quota_grant", g["id"], now, a=debit, b=0)
            conn.execute("""INSERT INTO peer_grant_call_shards VALUES(?,?,1,?,?)
                ON CONFLICT(origin_node,natural_key) DO UPDATE SET v24_calls=v24_calls+1,
                v24_cost=v24_cost+excluded.v24_cost,updated_at=excluded.updated_at""",
                (self.peer.config.node_id, natural, debit, now))
        return debit

    def _record_call_locked(self, conn, lease, success, now):
        subject, day = lease["subject_id"], lease["pt_date"]
        for bid in ([lease["bucket_id"], "__total__"] if success else [lease["bucket_id"]]):
            conn.execute("""INSERT INTO daily_usage (subject_id,pt_date,bucket_id,success_count,error_count,updated_at)
                VALUES (?,?,?,?,?,?) ON CONFLICT(subject_id,pt_date,bucket_id) DO UPDATE SET
                success_count=success_count+excluded.success_count, error_count=error_count+excluded.error_count,
                updated_at=excluded.updated_at""", (subject, day, bid, int(success), int(not success), now))
            self.peer.bump(conn, "daily_usage", f"{subject}|{day}|{bid}", now, a=int(success), b=int(not success))

    def _transition_locked(self, conn, lease_id, state, *, forwarded=False, total_tokens=0,
                           record_error=False, cancel_absent=False):
        if state not in ("committed", "released", "orphaned_locked"):
            raise ValueError("Invalid lease state")
        now = db.time.time()
        # A migrated foreign lease can predate this host but carry a higher peer epoch.
        changed = conn.execute("""UPDATE quota_grant_leases SET state=?,updated_at=?
            WHERE lease_id=? AND state='reserved' AND (write_epoch<=? OR (? AND origin_node<>?))""",
            (state, now, lease_id, self.peer.current_write_epoch, not self.peer.enabled,
             self.peer.config.node_id)).rowcount
        lease = conn.execute("SELECT * FROM quota_grant_leases WHERE lease_id=?", (lease_id,)).fetchone()
        if not lease:
            if cancel_absent and state == "released":
                # Tombstone an ambiguous unsent reservation so a delayed reserve-lease RPC cannot create it.
                conn.execute("""INSERT OR IGNORE INTO quota_grant_leases (lease_id,natural_key,bucket_id,
                    grant_gen,write_epoch,origin_node,origin_boot_seq,is_admin_lease,cost,est_slots_bound,
                    created_at,updated_at,state,actual_cost,reserve_cost)
                    VALUES(?,'','',0,?,?,?,1,0,0,?,?,'released',0,0)""",
                    (lease_id, self.peer.current_write_epoch, self.peer.config.node_id,
                     self.peer.node_boot_seq, now, now))
                return {"state": "released", "actual_cost": 0}
            raise ValueError("Unknown lease or future epoch")
        if lease["state"] == "reserved":
            raise ValueError("Unknown lease or future epoch")
        if not changed:
            return {"state": lease["state"], "actual_cost": lease["actual_cost"]}
        actual_cost = 0
        if not lease["is_admin_lease"] and state != "released":
            actual_cost = self._grant_terminal_locked(conn, lease, state, now, total_tokens)
        # The peer materializer sums cost for orphaned leases, independently of user debits.
        cost = lease["reserve_cost"] if state == "orphaned_locked" else actual_cost
        conn.execute("UPDATE quota_grant_leases SET actual_cost=?,cost=? WHERE lease_id=?",
                     (actual_cost, cost, lease_id))
        if state == "committed":
            conn.execute("UPDATE api_keys SET total_used=total_used+1,updated_at=COALESCE(?,updated_at) WHERE key_id=?",
                         (None if self.peer.enabled else now, lease["key_id"]))
            self.peer.bump(conn, "api_key_used", lease["key_id"], now)
        if state == "committed" or record_error:
            self._record_call_locked(conn, lease, success=(state == "committed" and not record_error), now=now)
        if forwarded or total_tokens > 0 or state != "released":
            bound = (slots_bound(total_tokens, lease["benchmark"]) if total_tokens > 0
                     else max(lease["reserve_cost"], lease["est_slots_bound"]))
            node = self.peer.config.node_id
            conn.execute("""INSERT INTO upstream_attempt_events
                (origin_node,node_seq,pt_date,bucket_id,slots_bound,updated_at,lease_id)
                SELECT ?,COALESCE(MAX(node_seq),0)+1,?,?,?,?,? FROM upstream_attempt_events WHERE origin_node=?""",
                (node, lease["pt_date"] or db.pt_date_key(lease["created_at"]), lease["bucket_id"],
                 bound, now, lease_id, node))
        return {"state": state, "actual_cost": actual_cost}

    def _forget_lease(self, lease_id, result):
        res = self._live_reservations.pop(lease_id, None)
        if res:
            self._decrement_inflight_locked(res)
            res.apply_settlement(result)

    def settle_lease(self, lease_id, state, **kwargs):
        with self._lock:
            if self.peer.is_fenced:
                raise PermissionError("not_primary")
            with db.closing(self._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                result = self._transition_locked(conn, lease_id, state, **kwargs)
            self._forget_lease(lease_id, result)
            return result

    @staticmethod
    def _compensation_window(conn, lease_id, day, did, bid):
        # Stay within exact JSON integer range. Probe only the negative namespace.
        idx = -1 - int.from_bytes(hashlib.sha256(lease_id.encode()).digest()[:6], "big")
        while conn.execute("""SELECT 1 FROM quota_grants WHERE pt_date=? AND window_idx=?
                AND discord_id=? AND bucket_id=?""", (day, idx, did, bid)).fetchone():
            idx -= 1
        return idx

    @staticmethod
    def _remaining_orphan_cost(conn, lease):
        return conn.execute("""SELECT COALESCE(SUM(cost),0) FROM quota_grant_leases
            WHERE natural_key=? AND state='orphaned_locked' AND lease_id<>?""",
            (lease["natural_key"], lease["lease_id"])).fetchone()[0]

    @staticmethod
    def _remove_carried_lock(conn, lease, locked, ts):
        # A replacement grant includes the previous generation's locked balance.
        conn.execute("""UPDATE quota_grants SET orphaned_locked_quota=?,
            granted_quota=MAX(used_valid+?,granted_quota-MAX(0,orphaned_locked_quota-?)),
            updated_at=MAX(updated_at,?)
            WHERE pt_date=? AND window_idx=? AND discord_id=? AND bucket_id=? AND grant_gen>?""",
            (locked, locked, locked, ts, *lease["natural_key"].split("|", 3), lease["grant_gen"]))

    def _refund_orphan_locked(self, conn, lease, ts):
        natural, lid, cost = lease["natural_key"], lease["lease_id"], lease["cost"]
        parts = natural.split("|", 3)
        if len(parts) != 4 or parts[3] != lease["bucket_id"]:
            return False
        _, _, did, bid = parts
        day = db.pt_date_key(ts)
        g = conn.execute("""SELECT * FROM quota_grants WHERE pt_date=? AND window_idx=?
            AND discord_id=? AND bucket_id=?""", parts).fetchone()
        # Compute the post-release balance under BEGIN IMMEDIATE so the ledger is insert-only.
        locked = self._remaining_orphan_cost(conn, lease)
        restore = (g and g["grant_gen"] == lease["grant_gen"] and g["status"] in ("active", "exhausted")
                   and (g["expires_at"] > ts if g["expires_at"] > 0 else g["pt_date"] == day)
                   and g["used_valid"] < self.eff_limit(dict(g, orphaned_locked_quota=locked)))
        comp_key = ""
        if restore:
            resolution = "restored_in_place"
        elif (cost > 0 and not db.is_retired_ai_studio_model(bid)
              and (not g or g["audit_status"] != "exempt_retired")
              and conn.execute("""SELECT 1 FROM discord_users u LEFT JOIN user_standing_ledger s
                  ON s.discord_id=u.discord_id WHERE u.discord_id=? AND u.is_banned=0
                  AND COALESCE(s.permanent_banned,0)=0""", (did,)).fetchone()
              and not self.is_pre_blacklisted_locked(conn, did)):
            resolution = "compensated_24h"
            idx = self._compensation_window(conn, lid, day, did, bid)
            comp_key = f"{day}|{idx}|{did}|{bid}"
        else:
            resolution = "ineligible"

        if conn.execute("""INSERT OR IGNORE INTO quota_lease_refunds
                (lease_id,discord_id,bucket_id,natural_key,grant_gen,refunded_cost,resolution,comp_natural_key,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (lid, did, bid, natural, lease["grant_gen"], cost, resolution, comp_key, ts)).rowcount != 1:
            return False
        if conn.execute("""UPDATE quota_grant_leases SET state='released',actual_cost=0,cost=0,updated_at=?
                WHERE lease_id=? AND state='orphaned_locked' AND is_admin_lease=0""", (ts, lid)).rowcount != 1:
            return False
        if g and g["grant_gen"] > lease["grant_gen"]:
            self._remove_carried_lock(conn, lease, locked, ts)
        elif g:
            conn.execute("""UPDATE quota_grants SET orphaned_locked_quota=?,
                status=CASE WHEN ? THEN 'active' ELSE status END, updated_at=? WHERE id=?""",
                (locked, restore, ts, g["id"]))
        if comp_key:
            conn.execute("""INSERT INTO quota_grants (pt_date,window_idx,discord_id,bucket_id,
                granted_quota,expires_at,status,audit_status,created_at,updated_at)
                VALUES(?,?,?,?,?,?,'active','exempt_manual',?,?)""", (day, idx, did, bid, cost, ts+86400, ts, ts))
        return True

    def refund_orphaned_locked_leases(self, *, now=None):
        """Retry historical leases arriving from peers without advancing the first writer's cutoff."""
        ts = db.time.time() if now is None else float(now)
        count = 0
        with self._lock, db.closing(self._connect()) as conn:
            if self.peer.is_fenced or not self.peer.is_draw_primary():
                return 0
            key = "v302_orphan_refund_cutoff_ts"
            cutoff = conn.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()
            if not cutoff:
                with conn:
                    conn.execute("INSERT OR IGNORE INTO system_settings(key,value,updated_at) VALUES(?,?,?)",
                                 (key, str(ts), ts))
                cutoff = conn.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()
            cutoff_ts = float(cutoff[0])
            eligible = "state='orphaned_locked' AND is_admin_lease=0 AND created_at<=?"
            ids = conn.execute(f"""SELECT lease_id FROM quota_grant_leases WHERE {eligible}
                ORDER BY lease_id""", (cutoff_ts,)).fetchall()
            for (lid,) in ids:
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    lease = conn.execute(f"SELECT * FROM quota_grant_leases WHERE lease_id=? AND {eligible}",
                                         (lid, cutoff_ts)).fetchone()
                    if not lease or not self._refund_orphan_locked(conn, lease, ts):
                        conn.rollback()
                        continue
                    count += 1
        if count:
            self.peer.schedule_notify()
        return count

    def freeze_prior_boot(self, node, seq, exclude_ids=(), *, include_foreign=False):
        self._release_boot_leases(node, seq, exclude_ids, prior=True, include_foreign=include_foreign)

    def release_current_boot(self, exclude_ids=()):
        self._release_boot_leases(self.peer.config.node_id, self.peer.node_boot_seq, exclude_ids, prior=False)

    def _release_boot_leases(self, node, seq, exclude_ids, *, prior, include_foreign=False):
        if not self.peer.enabled and node != self.peer.config.node_id:
            return
        with self._lock:
            if not seq or seq <= 0 or self.peer.is_fenced or not self.peer.is_draw_primary():
                return
            excluded = set(exclude_ids)
            excluded.update(self.peer._memory_pending)
            excluded.update(self.peer._sidecars())
            comparison = "<" if prior else "="
            recover_foreign = include_foreign and prior and not self.peer.enabled
            with db.closing(self._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                # Recheck the queue in this transaction in case a settlement just arrived.
                ids = [r[0] for r in conn.execute(f"""SELECT lease_id FROM quota_grant_leases
                    WHERE state='reserved' AND ((origin_node=? AND origin_boot_seq{comparison}? AND write_epoch<=?)
                        OR (? AND origin_node<>?))
                    AND lease_id NOT IN (SELECT lease_id FROM pending_settlements) ORDER BY lease_id""",
                    (node, seq, self.peer.current_write_epoch, recover_foreign, node)) if r[0] not in excluded]
                for lid in ids:
                    self._transition_locked(conn, lid, "released")
            for lid in ids:
                self._forget_lease(lid, {"state": "released", "actual_cost": 0})
