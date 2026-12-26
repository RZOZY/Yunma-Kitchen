"""Durable reservations. Only the unfenced writer changes terminal state."""
from __future__ import annotations

from .. import db
from ..token_estimator import GOVERNED, pool_prefix, slots_bound, snapshot_benchmark, ticket_count, worst_total_tokens


class LeaseMixin:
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

    def _reserve_locked(self, conn, res, ts, output_limit, grant, origin):
        row = conn.execute("SELECT payload FROM matrix_snapshots WHERE bucket_id=?", (res.bucket_id,)).fetchone()
        benchmark = snapshot_benchmark(db._json_loads(row[0], {})) if row else 0
        if benchmark <= 0 and res.bucket_id in GOVERNED:
            benchmark = self.pool_min_benchmarks(conn)[pool_prefix(res.bucket_id)]
        admin = grant is None
        tokens = ((5*res.est_input_tokens + 3)//4 + max(output_limit, 131072) if admin
                  else worst_total_tokens(res.est_input_tokens, output_limit))
        node, boot = origin or (self.peer.config.node_id, self.peer.node_boot_seq)
        natural = "" if admin else self.grant_key(grant)
        conn.execute("""INSERT INTO quota_grant_leases (lease_id,natural_key,bucket_id,grant_gen,
            write_epoch,origin_node,origin_boot_seq,is_admin_lease,cost,est_slots_bound,created_at,
            updated_at,state,pt_date,subject_id,key_id,benchmark,reserve_cost,unit_tokens)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'reserved',?,?,?,?,?,?)""",
            (res.lease_id, natural, res.bucket_id, res.grant_gen, res.write_epoch,
             node, boot, int(admin), res.reserve_cost, slots_bound(tokens, benchmark), ts, ts, res.pt_date,
             res.subject_id, res.key_id, benchmark, res.reserve_cost, res.unit_tokens))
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

    def _transition_locked(self, conn, lease_id, state, *, forwarded=False, total_tokens=0, record_error=False):
        if state not in ("committed", "released", "orphaned_locked"):
            raise ValueError("Invalid lease state")
        now = db.time.time()
        changed = conn.execute("""UPDATE quota_grant_leases SET state=?,updated_at=?
            WHERE lease_id=? AND write_epoch<=? AND state='reserved'""",
            (state, now, lease_id, self.peer.current_write_epoch)).rowcount
        lease = conn.execute("SELECT * FROM quota_grant_leases WHERE lease_id=?", (lease_id,)).fetchone()
        if not lease or lease["state"] == "reserved":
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
                SELECT ?,COALESCE(MAX(node_seq),0)+1,?,?,?,? FROM upstream_attempt_events WHERE origin_node=?""",
                (node, lease["pt_date"] or db.pt_date_key(lease["created_at"]), lease["bucket_id"], bound, now, node))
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

    def freeze_prior_boot(self, node, seq):
        with self._lock:
            if not self.peer.is_draw_primary() or not seq:
                return
            with db.closing(self._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                ids = [r[0] for r in conn.execute("""SELECT lease_id FROM quota_grant_leases
                    WHERE state='reserved' AND origin_node=? AND origin_boot_seq<? AND write_epoch<=?""",
                    (node, seq, self.peer.current_write_epoch))]
                for lid in ids:
                    self._transition_locked(conn, lid, "orphaned_locked")
            for lid in ids:
                self._forget_lease(lid, {"state": "orphaned_locked", "actual_cost": 0})
