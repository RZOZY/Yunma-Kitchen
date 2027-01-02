"""Penalty decay, grant audits and draws inside the caller's transaction."""
from __future__ import annotations

import sqlite3
from typing import Any

from .lottery_schedule import draw_deadline


class LotterySettlementMixin:
    def _apply_penalty_delta_locked(
        self,
        conn: sqlite3.Connection,
        *,
        discord_id: str,
        pt_date: str,
        reason_code: str,
        delta_stacks: int,
        snapshot: str,
        ts: float,
    ) -> int:
        from . import lottery as _lottery

        table = "discord_users"
        urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (discord_id,)).fetchone()
        if not urow:
            table = "user_standing_ledger"
            urow = conn.execute("SELECT * FROM user_standing_ledger WHERE discord_id=?", (discord_id,)).fetchone()
        if not urow:
            return 0
        old = urow["penalty_stacks"]
        if reason_code == "auto_decay":
            uuid = _lottery.db.uuid
            uid = uuid.uuid5(uuid.NAMESPACE_URL, f"decay:{discord_id}:{pt_date}:{int(ts)}").hex
            legacy = f"decay:{discord_id}:{ts:.6f}"
            legacy_uid = uuid.uuid5(uuid.NAMESPACE_URL, legacy).hex
            # A replay can restore either clock independently of the original event.
            ledger = conn.execute("SELECT last_decay_at FROM user_standing_ledger WHERE discord_id=?",
                                  (discord_id,)).fetchone()
            last_decay = max(urow["last_decay_at"], ledger[0] if ledger else 0)
            if last_decay >= ts or conn.execute(
                "SELECT 1 FROM penalty_events WHERE uid IN (?,?,?)", (uid, legacy_uid, legacy)
            ).fetchone():
                advanced = max(ts, last_decay)
                updated = max(advanced, urow["updated_at"])
                conn.execute(f"""UPDATE {table} SET last_decay_at=?,updated_at=?
                    WHERE discord_id=?""", (advanced, updated, discord_id))
                self._sync_standing_locked(conn, discord_id, updated)
                return old
        else:
            uid = _lottery.db.uuid.uuid4().hex
        new_stacks = min(4, max(0, old + int(delta_stacks)))
        manual = urow["freeze_source"] == "admin_manual"
        source = "admin_manual" if manual else ("auto_stacks" if new_stacks >= 3 else "")
        reason = urow["freeze_reason"] if manual else (f"累计违规惩罚达 {new_stacks} 层" if source else "")
        violation = ts if delta_stacks > 0 else urow["last_violation_at"]
        decay = ts if reason_code == "auto_decay" else urow["last_decay_at"]
        conn.execute(f"""UPDATE {table} SET penalty_stacks=?, application_frozen=?, freeze_reason=?,
            freeze_source=?, last_violation_at=?, last_decay_at=?, updated_at=? WHERE discord_id=?""",
            (new_stacks, int(bool(source)), reason, source, violation, decay, ts, discord_id))
        conn.execute(
            """
            INSERT INTO penalty_events (uid, discord_id, pt_date, reason_code, delta_stacks, stacks_after, snapshot, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, discord_id, pt_date, reason_code, new_stacks - old, new_stacks, snapshot[:500], ts),
        )
        self._sync_standing_locked(conn, discord_id, ts)
        return new_stacks

    @staticmethod
    def _next_decay(row):
        return max(row["last_violation_at"] + 72*3600, row["last_decay_at"] + 86400) if row["penalty_stacks"] else 0

    def _decay_locked(self, conn, ts):
        from . import lottery as _lottery

        for row in conn.execute("""SELECT * FROM discord_users WHERE penalty_stacks>0
                AND last_violation_at>0 AND last_violation_at<=? AND last_decay_at<=?""",
                (ts-72*3600, ts-86400)).fetchall():
            due = self._next_decay(row)
            while due <= ts:
                remaining = self._apply_penalty_delta_locked(conn, discord_id=row["discord_id"],
                    pt_date=_lottery.db.pt_date_key(due), reason_code="auto_decay", delta_stacks=-1,
                    snapshot="连续 72 小时无新增违规，自动减免一层", ts=due)
                if not remaining:
                    break
                latest = conn.execute("SELECT last_decay_at FROM discord_users WHERE discord_id=?",
                                      (row["discord_id"],)).fetchone()[0]
                due = max(due, latest) + 86400

    def _reclaim_and_audit_due_grants_locked(self, conn, ts, *, terminal_grant=None):
        """Run under BEGIN IMMEDIATE. Only durable reservations still in 'reserved' count."""
        from . import lottery as _lottery

        if terminal_grant is None:
            due = """((expires_at>0 AND expires_at<=?) OR (expires_at<=0 AND pt_date<?))"""
            args = (ts, _lottery.db.pt_date_key(ts))
            conn.execute(f"""UPDATE quota_grants SET audit_status='exempt_manual', updated_at=?,
                status=CASE WHEN status='active' THEN 'expired' ELSE status END
                WHERE window_idx=0 AND (status='active' OR audit_status='pending') AND {due}""", (ts, *args))
            grants = conn.execute(f"""SELECT * FROM quota_grants WHERE window_idx>=1
                AND (status='active' OR audit_status='pending') AND {due} ORDER BY id""", args).fetchall()
        else:
            grants = [terminal_grant]

        pending_grants = []
        for g in grants:
            reserved = conn.execute("""SELECT COALESCE(SUM(reserve_cost),0) FROM quota_grant_leases
                WHERE natural_key=? AND grant_gen=? AND state='reserved'""",
                (self.grant_key(g), g["grant_gen"])).fetchone()[0]
            if g["status"] in ("active", "expired_reclaimed"):
                reclaim = max(0, self.eff_limit(g) - g["used_valid"] - reserved)
                if reclaim or g["status"] == "active":
                    conn.execute("""UPDATE quota_grants SET status='expired_reclaimed',
                        reclaimed_quota=reclaimed_quota+?, updated_at=? WHERE id=?""", (reclaim, ts, g["id"]))
            if not reserved and g["audit_status"] == "pending":
                pending_grants.append(g)
        if not pending_grants:
            return 0
        maint = conn.execute("SELECT value FROM system_settings WHERE key='site_maintenance_closed'").fetchone()
        closed = bool(maint and str(maint[0]).strip().lower() in ("1", "true", "yes"))
        buckets_by_id = {
            str(r["id"]): int(r["min_claim"] or 10)
            for r in conn.execute("SELECT id, min_claim FROM model_buckets").fetchall()
        }
        outage_cache: dict[tuple[float, float, str], bool] = {}
        audited_count = 0

        for g in pending_grants:
            gid = int(g["id"])
            g_day = str(g["pt_date"])
            bid = str(g["bucket_id"])
            did = str(g["discord_id"])
            w_idx = int(g["window_idx"])
            g_status = str(g["status"])

            if g_status == "revoked_junk":
                conn.execute(
                    "UPDATE quota_grants SET audit_status='already_penalized_junk', updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            # Physical logs may span two PT dates during one Beijing grant.
            start, end = g["created_at"], g["expires_at"] or ts
            okey = (start, end, bid)
            exempt = closed or g["shortened_exempt"]
            if not exempt and okey not in outage_cache:
                lrow = conn.execute(
                    """
                    SELECT COUNT(*) AS tot,
                           SUM(CASE WHEN status_code >= 429 THEN 1 ELSE 0 END) AS up_err
                    FROM request_logs WHERE ts>=? AND ts<? AND bucket_id=? AND status_code != 499
                    AND error_type NOT IN ('rpm_limit_exceeded','bucket_quota_exceeded','bucket_quota_exhausted',
                        'grant_quota_exhausted','insufficient_grant_for_large_context','context_too_large',
                        'user_carbon_inflight','client_closed','client_closed_after_output','cluster_sync_degraded')
                    """,
                    (start, end, bid),
                ).fetchone()
                tot_calls = int(lrow["tot"] or 0) if lrow else 0
                up_errs = int(lrow["up_err"] or 0) if lrow else 0
                outage_cache[okey] = tot_calls >= 5 and (up_errs / max(1, tot_calls)) > 0.40

            if exempt or outage_cache[okey]:
                conn.execute(
                    "UPDATE quota_grants SET audit_status='exempt_outage', updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            non_returned_q = max(0, g["granted_quota"] - g["returned_eligible"] - g["orphaned_locked_quota"])
            if non_returned_q <= 0:
                conn.execute(
                    "UPDATE quota_grants SET audit_status='exempt_returned', waste_ratio=0.0, updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            easter_egg_q = max(0, int(g["easter_egg_quota"] or 0))
            q_eff = max(0, non_returned_q - easter_egg_q)
            if q_eff <= 0:
                conn.execute(
                    "UPDATE quota_grants SET audit_status='exempt_easter_egg', waste_ratio=0.0, updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            used_v = min(q_eff, max(0, int(g["used_valid"] or 0)))
            waste_r = round((q_eff - used_v) / float(q_eff), 4)
            conn.execute(
                """
                UPDATE quota_grants
                SET audit_status='audited', waste_ratio=?, updated_at=?
                WHERE id=?
                """,
                (waste_r, ts, gid),
            )
            audited_count += 1

            if used_v == 0:
                self._apply_penalty_delta_locked(
                    conn,
                    discord_id=did,
                    pt_date=g_day,
                    reason_code="zero_usage",
                    delta_stacks=2,
                    snapshot=f"{g_day} 第 {w_idx} 锅中签 {bid} 共 {q_eff} 次，到期 0 次使用（浪费度 100%）",
                    ts=ts,
                )
            elif (q_eff - used_v) * 10 > q_eff * 7:
                pct = int(round(waste_r * 100))
                self._apply_penalty_delta_locked(
                    conn,
                    discord_id=did,
                    pt_date=g_day,
                    reason_code="high_waste",
                    delta_stacks=1,
                    snapshot=f"{g_day} 第 {w_idx} 锅中签 {bid} 有效持有 {q_eff} 次，仅使用 {used_v} 次（浪费度 {pct}% > 70%）",
                    ts=ts,
                )
            elif (q_eff - used_v) * 10 <= q_eff * 4:
                min_c = buckets_by_id.get(bid, 10)
                if q_eff >= max(1, min_c // 2):
                    urow = conn.execute(
                        "SELECT penalty_stacks FROM discord_users WHERE discord_id = ?",
                        (did,),
                    ).fetchone()
                    if urow and urow["penalty_stacks"] > 0:
                        self._apply_penalty_delta_locked(
                            conn,
                            discord_id=did,
                            pt_date=g_day,
                            reason_code="good_fulfillment",
                            delta_stacks=-1,
                            snapshot=f"{g_day} 第 {w_idx} 锅中签 {bid} 良性履约（使用 {used_v}/{q_eff} 次，浪费度 <= 40%），自动消除 1 层 DEBUFF",
                            ts=ts,
                        )
        return audited_count

    @staticmethod
    def _remaining_pots_locked(conn, draw_ts):
        from . import lottery as _lottery

        count = conn.execute("""SELECT COUNT(*) FROM lottery_windows
            WHERE is_bonus=0 AND status IN ('pending','awaiting_snapshot') AND end_ts>=? AND end_ts<?""",
            (draw_ts, _lottery.db.next_pt_midnight_ts(draw_ts))).fetchone()[0]
        return max(1, count)

    def _compute_window_bucket_pools_locked(self, conn, *, draw_ts, buckets, ts):
        from .capacity import HELIUM, NEON

        rem_pots = self._remaining_pots_locked(conn, draw_ts)
        out = {}
        shared = {}
        for b in buckets:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            if bid in (NEON, HELIUM) and not shared:
                shared = self._joint_capacity(conn, ts, draw_ts)
            capacity = shared.get(bid) or self.pool_capacity(conn, bid, ts, draw_ts=draw_ts)
            headroom = capacity["physical_headroom"]
            available = headroom // rem_pots
            out[bid] = {
                "capacity": capacity,
                "available": available,
                "rem_pots": rem_pots,
            }
        return out

    def _settle_single_window_locked(
        self,
        conn: sqlite3.Connection,
        w_row: sqlite3.Row,
        *,
        cfg: dict[str, Any],
        buckets: list[dict[str, Any]],
        ts: float,
    ) -> str:
        from . import lottery as _lottery

        w_day = str(w_row["pt_date"])
        w_idx = int(w_row["window_idx"])
        is_bonus = bool(w_row["is_bonus"])
        seed = str(w_row["server_seed"])

        draw_ts = float(w_row["end_ts"])
        # pt_date on a window is its Beijing schedule key. Only the close
        # instant determines which Pacific inventory and reset apply.
        quota_day = _lottery.db.pt_date_key(draw_ts)
        deadline = draw_deadline(draw_ts)
        summary = _lottery.db._json_loads(w_row["summary_json"], {})
        buckets_by_id = {b["id"]: b for b in buckets}
        unresolved = [b for b in buckets if b["id"] not in summary]
        ready = set()
        if ts < deadline:
            ready = {r[0] for r in conn.execute("""
                SELECT bucket_id FROM matrix_snapshots
                WHERE pt_date=? AND sampled_at BETWEEN ? AND ?
            """, (quota_day, draw_ts - 2.0, ts))}
        ready_buckets = [b for b in unresolved if b["id"] in ready]
        pools = self._compute_window_bucket_pools_locked(
            conn, draw_ts=draw_ts, buckets=ready_buckets, ts=ts,
        ) if ready_buckets else {}
        if not pools and ts < deadline and unresolved and w_row["status"] == "awaiting_snapshot":
            return "awaiting_snapshot"
        expires_at = self._next_regular_end_locked(conn, draw_ts) if pools else 0
        if ts >= deadline:
            for b in unresolved:
                summary[b["id"]] = {"void_outage": True, "winners": 0, "granted_sum": 0}

        pending_apps = conn.execute(
            "SELECT * FROM lottery_applications WHERE pt_date=? AND window_idx=? AND status='pending' ORDER BY id ASC",
            (w_day, w_idx),
        ).fetchall()

        is_final_regular = not is_bonus and any(p["rem_pots"] == 1 for p in pools.values())
        active_grant_map: dict[str, tuple[int, str]] = {
            str(r["discord_id"]): (int(r["id"]), r["bucket_id"])
            for r in self.active_grants(conn, ts, draw_ts=draw_ts)
        }

        by_bucket_apps: dict[str, list[dict[str, Any]]] = {}
        for app in pending_apps:
            did = str(app["discord_id"])
            bid = str(app["bucket_id"])
            app_id = int(app["id"])
            urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
            b_spec = buckets_by_id.get(bid)
            if (
                urow is None
                or b_spec is None
                or bool(urow["is_banned"])
                or str(urow["guild_status"] or "active") != "active"
                or bool(urow["application_frozen"])
                or int(urow["penalty_stacks"] or 0) >= _lottery.db.FREEZE_PENALTY_STACKS
                or did in active_grant_map
            ):
                conn.execute(
                    "UPDATE lottery_applications SET status='disqualified', note='结算时账号不符合申领条件或已持有有效额度', updated_at=? WHERE id=?",
                    (ts, app_id),
                )
                continue
            if bid not in pools:
                if ts >= deadline:
                    conn.execute("""UPDATE lottery_applications SET status='cancelled_outage',
                        note='开奖快照超时免责流局', updated_at=? WHERE id=? AND status='pending'""", (ts, app_id))
                continue
            if ts >= expires_at:
                conn.execute("""UPDATE lottery_applications SET status='lost', note='使用周期已过',
                    updated_at=? WHERE id=?""", (ts, app_id))
                continue
            if pools[bid]["capacity"]["block_reason"] or pools[bid]["available"] < b_spec["min_claim"]:
                conn.execute("""UPDATE lottery_applications SET status='lost', note='开奖时可发容量不足',
                    updated_at=? WHERE id=?""", (ts, app_id))
                continue
            loss_k = int(urow["daily_loss_streak"] or 0) if str(urow["loss_streak_date"] or "") == w_day else 0
            p_stacks = int(urow["penalty_stacks"] or 0)
            q_req = int(app["requested_quota"])
            w_val = _lottery.db.compute_applicant_weight(
                requested_quota=q_req,
                min_claim=int(b_spec["min_claim"]),
                alpha=cfg["weight_alpha"],
                loss_streak=loss_k,
                pity_multiplier=cfg["pity_multiplier"],
                penalty_stacks=p_stacks,
                penalty_factor=cfg["penalty_factor"],
            )
            by_bucket_apps.setdefault(bid, []).append(
                {
                    "app_id": app_id,
                    "discord_id": did,
                    "requested_quota": q_req,
                    "weight": w_val,
                    "loss_streak_before": loss_k,
                }
            )

        # Only this attempt’s ready buckets may give or receive final-pot gifts.
        all_valid_cands = {}
        rem_by_bucket = {}
        for bid, pinfo in pools.items():
            cands = by_bucket_apps.get(bid, [])
            available = pinfo["available"]
            if ts >= expires_at or pinfo["capacity"]["block_reason"] or available < buckets_by_id[bid]["min_claim"]:
                available = 0  # No cross-pool gifts from an unavailable bucket either.
            drawn, rem_pool = _lottery.db.run_weighted_bucket_draw(
                server_seed=seed,
                pt_date=w_day,
                window_idx=w_idx,
                bucket_id=bid,
                pool_available=available,
                applicants=cands,
            )
            winners_cnt = 0
            granted_sum = 0
            for item in drawn:
                did = item["discord_id"]
                all_valid_cands[did] = {**item, "bucket_id": bid}
                if item["won"]:
                    winners_cnt += 1
                    g_q = int(item["granted_quota"])
                    granted_sum += g_q
                    conn.execute(
                        """
                        UPDATE lottery_applications
                        SET status='won', granted_quota=?, final_weight=?, draw_score=?, updated_at=?
                        WHERE id=?
                        """,
                        (g_q, item["weight"], round(float(item["score"]), 6), ts, item["app_id"]),
                    )
                    grant = conn.execute(
                        """
                        INSERT INTO quota_grants
                        (pt_date, window_idx, discord_id, bucket_id, granted_quota, used_valid,
                         returned_quota, returned_eligible, junk_strikes, status, audit_status, created_at, updated_at, expires_at)
                        VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 'active', 'pending', ?, ?, ?)
                        """,
                        (w_day, w_idx, did, bid, g_q, ts, ts, expires_at),
                    )
                    active_grant_map[did] = (grant.lastrowid, bid)
                    conn.execute(
                        "UPDATE discord_users SET loss_streak_date=?, daily_loss_streak=0, updated_at=? WHERE discord_id=?",
                        (w_day, ts, did),
                    )
                else:
                    new_streak = int(item["loss_streak_before"]) + 1
                    conn.execute(
                        """
                        UPDATE lottery_applications
                        SET status='lost', granted_quota=0, final_weight=?, draw_score=?, updated_at=?
                        WHERE id=?
                        """,
                        (item["weight"], round(float(item["score"]), 6), ts, item["app_id"]),
                    )
                    conn.execute(
                        "UPDATE discord_users SET loss_streak_date=?, daily_loss_streak=?, updated_at=? WHERE discord_id=?",
                        (w_day, new_streak, ts, did),
                    )
            rem_by_bucket[bid] = rem_pool
            summary[bid] = {
                "pool_available": available,
                "rem_pots": pinfo["rem_pots"],
                "expires_at": expires_at,
                "applicants": len(cands),
                "winners": winners_cnt,
                "granted_sum": granted_sum,
                "rolled_over": rem_pool,
            }

        # Finish every normal draw first, then run global Priority 1 (same-bucket losers)
        # -> Priority 2 (cross-bucket losers) -> Priority 3 (same-bucket winners add-on).
        if is_final_regular and all_valid_cands:
            awards_by_bucket: dict[str, list[dict[str, Any]]] = {b_id: [] for b_id in rem_by_bucket}
            for kind in ("easter_egg", "easter_egg_cross", "easter_egg_addon"):
                for bid in list(rem_by_bucket):
                    rem_left = rem_by_bucket[bid]
                    if rem_left <= 0:
                        continue
                    cap_gift = max(1, int(buckets_by_id[bid].get("max_claim", 30)))
                    rng = _lottery.db.random.Random(_lottery.db.hmac.new(
                        seed.encode("utf-8"), f"easter_egg:{kind}:{w_day}:{w_idx}:{bid}".encode("utf-8"),
                        _lottery.db.hashlib.sha256,
                    ).digest())
                    candidates: list[str] = []
                    for did, cand in sorted(all_valid_cands.items()):
                        if kind == "easter_egg":
                            if not cand["won"] and cand["bucket_id"] == bid and did not in active_grant_map:
                                candidates.append(did)
                        elif kind == "easter_egg_cross":
                            if not cand["won"] and cand["bucket_id"] != bid and did not in active_grant_map:
                                candidates.append(did)
                        else:
                            if cand["won"] and cand["bucket_id"] == bid and active_grant_map.get(did, (0, ""))[1] == bid:
                                candidates.append(did)
                    if not candidates:
                        continue
                    rng.shuffle(candidates)
                    for did in candidates:
                        if not rem_left:
                            break
                        gift = min(rem_left, cap_gift)
                        rem_left -= gift
                        app_id = all_valid_cands[did]["app_id"]
                        if kind == "easter_egg_addon":
                            gid = active_grant_map[did][0]
                            conn.execute("""
                                UPDATE quota_grants SET granted_quota=granted_quota+?,
                                    easter_egg_quota=easter_egg_quota+?, updated_at=? WHERE id=?
                            """, (gift, gift, ts, gid))
                            note = f"彩蛋加餐：额外幸运获赠 +{gift} 次（加餐免浪费核算）"
                            conn.execute("""
                                UPDATE lottery_applications SET granted_quota=granted_quota+?,
                                    note=?, updated_at=? WHERE id=?
                            """, (gift, note, ts, app_id))
                        else:
                            grant = conn.execute("""
                                INSERT INTO quota_grants (pt_date, window_idx, discord_id, bucket_id,
                                    granted_quota, easter_egg_quota, status, audit_status, created_at, updated_at, expires_at)
                                VALUES (?, ?, ?, ?, ?, ?, 'active', 'exempt_easter_egg', ?, ?, ?)
                            """, (w_day, w_idx, did, bid, gift, gift, ts, ts, expires_at))
                            active_grant_map[did] = (grant.lastrowid, bid)
                            source = "尾盘" if kind == "easter_egg" else "跨池"
                            note = f"彩蛋锦鲤：{source}幸运获赠 {gift} 次（免浪费核算）"
                            conn.execute("""
                                UPDATE lottery_applications SET bucket_id=?, status='won', granted_quota=?,
                                    note=?, updated_at=? WHERE id=?
                            """, (bid, gift, note, ts, app_id))
                            conn.execute("""
                                UPDATE discord_users SET daily_loss_streak=0, loss_streak_date=?,
                                    updated_at=? WHERE discord_id=?
                            """, (w_day, ts, did))
                            summary[bid]["winners"] += 1
                        awards_by_bucket[bid].append({"discord_id": did, "quota": gift, "kind": kind})
                    rem_by_bucket[bid] = rem_left
            for bid, awards in awards_by_bucket.items():
                gifted = sum(a["quota"] for a in awards)
                summary[bid].update(rolled_over=rem_by_bucket[bid], easter_egg_granted_sum=gifted,
                                    easter_egg_awards=awards)
                summary[bid]["granted_sum"] += gifted

        if buckets_by_id.keys() - summary.keys():
            status = "awaiting_snapshot"
        elif summary and all(result.get("void_outage") for result in summary.values()):
            status = "void_unsettled"
        else:
            status = "settled"
        conn.execute(
            "UPDATE lottery_windows SET status=?, settled_at=?, summary_json=? WHERE pt_date=? AND window_idx=?",
            (status, 0 if status == "awaiting_snapshot" else ts, _lottery.db._json_dumps(summary), w_day, w_idx),
        )
        return status
