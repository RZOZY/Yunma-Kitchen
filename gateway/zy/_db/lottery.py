from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from .. import db
from ..identity import _AVATAR, identity
from ..lottery_engine import BJT_TZ, parse_window_times_bjt
from ..time_utils import bjt_date_key
from .standing import PreBlacklistError


def evenly_spaced_window_times(count: int | str) -> str:
    if not db.re.fullmatch(r"[1-8]", str(count).strip()):
        raise ValueError("每日锅数须为 1 至 8 的整数")
    count = int(count)
    return ",".join(f"{minute // 60:02d}:{minute % 60:02d}"
                    for minute in (i * 1440 // count for i in range(count)))


def build_bjt_rolling_schedule(bjt_date: str, window_times_raw: str, window_minutes: int) -> list[db.WindowSlot]:
    """Number windows by Beijing start date. The last may close after midnight."""
    midnight = datetime.combine(date.fromisoformat(bjt_date), datetime.min.time(), BJT_TZ).timestamp()
    times = sorted(parse_window_times_bjt(window_times_raw))
    starts = [midnight + h * 3600 + m * 60 for h, m in times]
    starts.append(starts[0] + 86400)
    duration = max(1, min(360, window_minutes)) * 60
    return [db.WindowSlot(bjt_date, i + 1, f"{h:02d}:{m:02d}", starts[i],
                          min(starts[i] + duration, starts[i + 1]))
            for i, (h, m) in enumerate(times)]


class LotteryMixin:
    _ACTIVE_GRANT = """status='active' AND granted_quota > returned_quota + reclaimed_quota + orphaned_locked_quota + used_valid
        AND ((expires_at <= 0 AND pt_date=?) OR (expires_at > 0 AND expires_at > ?))"""

    # Beijing rolling lottery, waste audit and appeals

    def is_lottery_mode_enabled(self) -> bool:
        return True

    def get_lottery_config(self) -> dict[str, Any]:
        with self._lock, db.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            settings = dict(conn.execute("SELECT key,value FROM system_settings"))
            limits = db.thresholds(settings, self.pool_min_benchmarks(conn))

        def _f(key: str, default: float, lo: float, hi: float) -> float:
            try:
                value = float(settings.get(key) or default)
                return max(lo, min(hi, value)) if db.math.isfinite(value) else default
            except ValueError:
                return default

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(float(settings.get(key) or default))))
            except (ValueError, OverflowError):
                return default

        times = settings.get("lottery_window_times_bjt") or db.DEFAULT_WINDOW_TIMES_BJT
        return {
            **limits,
            "enabled": self.is_lottery_mode_enabled(),
            "window_times_bjt": times,
            "daily_window_count": len(parse_window_times_bjt(times)),
            "window_minutes": _i("lottery_window_minutes", db.DEFAULT_WINDOW_MINUTES, 1, 360),
            "pool_safety_ratio": _f("lottery_pool_safety_ratio", db.DEFAULT_POOL_SAFETY_RATIO, 0.1, 1.0),
            "weight_alpha": db.DEFAULT_WEIGHT_ALPHA,
            "pity_multiplier": db.DEFAULT_PITY_MULTIPLIER,
            "penalty_factor": db.DEFAULT_PENALTY_FACTOR,
            "freeze_stacks": db.FREEZE_PENALTY_STACKS,
            "waste_threshold_pct": 70,
        }

    def resolve_bucket_daily_pool(
        self, bucket: dict[str, Any], *, caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None,
    ) -> int:
        return self._raw_bucket_daily_pool(bucket, caps_map=caps_map, safety_ratio=safety_ratio)

    def _raw_bucket_daily_pool(
        self,
        bucket: dict[str, Any],
        *,
        caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None,
    ) -> int:
        ov = int(bucket.get("daily_pool_override", -1))
        caps = self._load_cached_upstream_caps() if caps_map is None else caps_map
        ratio = (
            self.get_lottery_config()["pool_safety_ratio"]
            if safety_ratio is None
            else max(0.1, min(1.0, float(safety_ratio)))
        )
        bid = str(bucket["id"])
        raw_cap = max(0, int(caps.get(bid, 0))) if caps else 0
        return int((min(raw_cap, ov) if ov >= 0 else raw_cap) * ratio)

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
        table = "discord_users"
        urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (discord_id,)).fetchone()
        if not urow:
            table = "user_standing_ledger"
            urow = conn.execute("SELECT * FROM user_standing_ledger WHERE discord_id=?", (discord_id,)).fetchone()
        if not urow:
            return 0
        old = urow["penalty_stacks"]
        new_stacks = min(4, max(0, old + int(delta_stacks)))
        manual = urow["freeze_source"] == "admin_manual"
        source = "admin_manual" if manual else ("auto_stacks" if new_stacks >= 3 else "")
        reason = urow["freeze_reason"] if manual else (f"累计违规惩罚达 {new_stacks} 层" if source else "")
        violation = ts if delta_stacks > 0 else urow["last_violation_at"]
        decay = ts if reason_code == "auto_decay" else urow["last_decay_at"]
        conn.execute(f"""UPDATE {table} SET penalty_stacks=?, application_frozen=?, freeze_reason=?,
            freeze_source=?, last_violation_at=?, last_decay_at=?, updated_at=? WHERE discord_id=?""",
            (new_stacks, int(bool(source)), reason, source, violation, decay, ts, discord_id))
        uid = db.uuid.uuid4().hex
        if reason_code == "auto_decay":
            uid = db.uuid.uuid5(db.uuid.NAMESPACE_URL, f"decay:{discord_id}:{ts:.6f}").hex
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
        for row in conn.execute("""SELECT * FROM discord_users WHERE penalty_stacks>0
                AND last_violation_at>0 AND last_violation_at<=? AND last_decay_at<=?""",
                (ts-72*3600, ts-86400)).fetchall():
            due = self._next_decay(row)
            while due <= ts:
                remaining = self._apply_penalty_delta_locked(conn, discord_id=row["discord_id"],
                    pt_date=db.pt_date_key(due), reason_code="auto_decay", delta_stacks=-1,
                    snapshot="连续 72 小时无新增违规，自动减免一层", ts=due)
                if not remaining:
                    break
                due += 86400

    def standing_notice(self, did):
        ts = db.time.time()
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._decay_locked(conn, ts)
            row = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
            if not row:
                return {}
            grant = conn.execute(f"SELECT junk_strikes FROM quota_grants WHERE discord_id=? AND {self._ACTIVE_GRANT}",
                                 (did, db.pt_date_key(ts), ts)).fetchone()
            events = [dict(event_uid="pe_" + str(e["uid"] or e["id"]), created_at=int(e["created_at"]),
                           kind=e["reason_code"], delta_stacks=e["delta_stacks"],
                           title=e["snapshot"] or e["reason_code"], detail="连续 72 小时无新违规后，每日自动减免一层。")
                      for e in conn.execute("SELECT * FROM penalty_events WHERE discord_id=? ORDER BY created_at DESC,id DESC LIMIT 8", (did,))]
            return dict(penalty_stacks=row["penalty_stacks"], penalty_cap=4,
                        weight_factor=db.DEFAULT_PENALTY_FACTOR ** row["penalty_stacks"],
                        application_frozen=bool(row["application_frozen"]), freeze_source=row["freeze_source"],
                        code_strike_count=row["code_strike_count"], code_strike_limit=3,
                        active_junk_strikes=grant[0] if grant else 0, junk_strike_limit=db.JUNK_STRIKE_LIMIT,
                        next_auto_decay_at=db.math.ceil(self._next_decay(row)), events=events)

    @staticmethod
    def release_preview(self_or_row, row_or_ts, ts=None, conn=None):
        if ts is not None:
            store = self_or_row
            row = row_or_ts
            cur_ts = float(ts)
        else:
            store = None
            row = self_or_row
            cur_ts = float(row_or_ts)

        has_pending = False
        if conn is not None:
            try:
                cur = conn.execute(
                    "SELECT 1 FROM lottery_windows WHERE status='pending' AND start_ts <= ? AND ? < end_ts LIMIT 1",
                    (cur_ts, cur_ts),
                )
                has_pending = cur.fetchone() is not None
            except Exception:
                has_pending = False
        elif store is not None and hasattr(store, "_connect"):
            try:
                with store._connect() as c:
                    cur = c.execute(
                        "SELECT 1 FROM lottery_windows WHERE status='pending' AND start_ts <= ? AND ? < end_ts LIMIT 1",
                        (cur_ts, cur_ts),
                    )
                    has_pending = cur.fetchone() is not None
            except Exception:
                has_pending = False

        fields = dict(row)
        total = max(0, row["granted_quota"] - row["returned_quota"]
                    - fields.get("reclaimed_quota", 0) - fields.get("orphaned_locked_quota", 0))
        used = row["used_valid"]
        rem = max(0, total - used)
        deadline = row["created_at"] + 10800
        ok = rem > 0 and (cur_ts <= deadline or used * 5 >= total or has_pending)
        hint = (f"退回剩余 {rem} 次额度将 100% 免除浪费审计。" if ok else
                f"领票已超过 3 小时，请有效使用至 20%（至少 {(total+4)//5} 次）后再退票。")
        return dict(can_release=ok, is_exempt=ok, used_pct=used*100//max(total, 1),
                    free_deadline_ts=int(deadline), refundable_quota=rem if ok else 0, hint=hint)

    @staticmethod
    def _next_regular_end_locked(conn, after):
        row = conn.execute("""SELECT end_ts FROM lottery_windows
            WHERE is_bonus=0 AND end_ts>? ORDER BY end_ts LIMIT 1""", (after,)).fetchone()
        if not row:
            raise ValueError("缺少下一常规锅排班")
        return float(row[0])

    @staticmethod
    def _open_window_locked(conn, ts):
        return conn.execute("""SELECT * FROM lottery_windows
            WHERE status='pending' AND start_ts<=? AND end_ts>?
            ORDER BY start_ts DESC, window_idx LIMIT 1""", (ts, ts)).fetchone()

    @staticmethod
    def _shorten_cycle_locked(conn, deadline, ts):
        conn.execute("""UPDATE quota_grants SET expires_at=?, shortened_exempt=1, updated_at=?
            WHERE status='active' AND window_idx>=1 AND expires_at>?""", (deadline, ts, deadline))

    def _ensure_day_windows_locked(self, conn, cfg, ts):
        today = db.bjt_now(ts).date()
        previous = conn.execute("""SELECT MIN(end_ts) FROM lottery_windows
            WHERE is_bonus=0 AND end_ts>?""", (ts,)).fetchone()[0]
        for offset in (-1, 0, 1):
            day = (today + timedelta(days=offset)).isoformat()
            slots = build_bjt_rolling_schedule(day, cfg["window_times_bjt"], cfg["window_minutes"])
            self._sync_schedule_locked(conn, day, slots, ts)
        if previous is not None:
            deadline = self._next_regular_end_locked(conn, ts)
            if deadline < previous:
                self._shorten_cycle_locked(conn, deadline, ts)

    @staticmethod
    def _sync_schedule_locked(conn, pt_day, scheduled_slots, ts):
        existing_rows = {
            int(r["window_idx"]): r
            for r in conn.execute(
                "SELECT * FROM lottery_windows WHERE pt_date = ? ORDER BY window_idx ASC",
                (pt_day,),
            ).fetchall()
        }
        scheduled_indices = {s.window_idx for s in scheduled_slots}
        for slot in scheduled_slots:
            ex = existing_rows.get(slot.window_idx)
            if ex is None:
                seed = db.secrets.token_hex(32)
                shash = db.hashlib.sha256(seed.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT INTO lottery_windows
                    (pt_date, window_idx, label_bjt, start_ts, end_ts, is_bonus, status, server_seed, seed_hash, summary_json, settled_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 0, 'pending', ?, ?, '{}', 0, ?)
                    """,
                    (pt_day, slot.window_idx, slot.label_bjt, slot.start_ts, slot.end_ts, seed, shash, ts),
                )
            elif ex["is_bonus"] or ex["manual_override"]:
                continue
            elif ex["status"] == "settled" and ex["end_ts"] <= ts:
                # A schedule edit can move an empty automatic draw back into the future.
                if (ex["label_bjt"], ex["start_ts"], ex["end_ts"]) == (slot.label_bjt, slot.start_ts, slot.end_ts):
                    continue
                conn.execute(
                    """
                    UPDATE lottery_windows AS w SET label_bjt=?, start_ts=?, end_ts=?,
                        status=CASE WHEN ? THEN 'pending' ELSE status END,
                        settled_at=CASE WHEN ? THEN 0 ELSE settled_at END,
                        summary_json=CASE WHEN ? THEN '{}' ELSE summary_json END
                    WHERE pt_date=? AND window_idx=? AND status='settled' AND manual_override=0
                      AND NOT EXISTS (SELECT 1 FROM lottery_applications a
                                      WHERE a.pt_date=w.pt_date AND a.window_idx=w.window_idx)
                      AND NOT EXISTS (SELECT 1 FROM quota_grants g
                                      WHERE g.pt_date=w.pt_date AND g.window_idx=w.window_idx)
                    """,
                    (slot.label_bjt, slot.start_ts, slot.end_ts, *([slot.end_ts > ts] * 3), pt_day, slot.window_idx),
                )
            elif ex["status"] == "pending" and (
                ex["label_bjt"], ex["start_ts"], ex["end_ts"]
            ) != (slot.label_bjt, slot.start_ts, slot.end_ts):
                conn.execute(
                    """
                    UPDATE lottery_windows
                    SET label_bjt=?, start_ts=?, end_ts=?, created_at=?
                    WHERE pt_date=? AND window_idx=? AND status='pending' AND manual_override=0
                    """,
                    (slot.label_bjt, slot.start_ts, slot.end_ts, ts, pt_day, slot.window_idx),
                )
        # Remove obsolete unsettled non-bonus slots if admin reduced window count
        for w_idx, ex in existing_rows.items():
            if (w_idx not in scheduled_indices and not ex["is_bonus"] and not ex["manual_override"]
                    and ex["status"] == "pending"):
                conn.execute("""UPDATE lottery_applications SET status='cancelled', note='管理员调整排班', updated_at=?
                    WHERE pt_date=? AND window_idx=? AND status='pending'""", (ts, pt_day, w_idx))
                conn.execute(
                    "DELETE FROM lottery_windows WHERE pt_date=? AND window_idx=? AND status='pending' AND manual_override=0",
                    (pt_day, w_idx),
                )

    def _reclaim_and_audit_due_grants_locked(self, conn, ts, *, terminal_grant=None):
        """Run under BEGIN IMMEDIATE. Only durable reservations still in 'reserved' count."""
        if terminal_grant is None:
            due = """((expires_at>0 AND expires_at<=?) OR (expires_at<=0 AND pt_date<?))"""
            args = (ts, db.pt_date_key(ts))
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
    def _remaining_pots_locked(conn, draw_ts, ts):
        count = conn.execute("""SELECT COUNT(*) FROM lottery_windows
            WHERE is_bonus=0 AND status='pending' AND end_ts>=? AND end_ts<?""",
            (draw_ts, db.next_pt_midnight_ts(ts))).fetchone()[0]
        return max(1, count)

    def _compute_window_bucket_pools_locked(self, conn, *, draw_ts, buckets, safety_ratio, ts):
        rem_pots = self._remaining_pots_locked(conn, draw_ts, ts)
        manual = dict(conn.execute(f"""SELECT bucket_id,
            SUM(MAX(0,granted_quota-returned_quota-reclaimed_quota-orphaned_locked_quota-used_valid))
            FROM quota_grants WHERE window_idx=0 AND {self._ACTIVE_GRANT}
            AND (expires_at<=0 OR expires_at>?) GROUP BY bucket_id""", (db.pt_date_key(ts), ts, draw_ts)))
        out = {}
        for b in buckets:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            capacity = self.pool_capacity(conn, bid, ts, safety_ratio, draw_ts=draw_ts)
            headroom = capacity["physical_headroom"]
            available = headroom // rem_pots
            out[bid] = {
                "capacity": capacity,
                "raw_daily": capacity["settled_effective_remaining"],
                "manual_reserved": manual.get(bid, 0),
                "daily_total": headroom + capacity["outstanding_committed"],
                "daily_pool_remaining": headroom,
                "daily_remaining": headroom,
                "base_share": available,
                "available": available,
                "rem_pots": rem_pots,
                "rollover": 0,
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
    ) -> dict[str, Any]:
        w_day = str(w_row["pt_date"])
        w_idx = int(w_row["window_idx"])
        is_bonus = bool(w_row["is_bonus"])
        seed = str(w_row["server_seed"])

        draw_ts = float(w_row["end_ts"])
        expires_at = self._next_regular_end_locked(conn, draw_ts)
        if ts >= expires_at:
            conn.execute(
                "UPDATE lottery_applications SET status='lost', note='使用周期已过', updated_at=? WHERE pt_date=? AND window_idx=? AND status='pending'",
                (ts, w_day, w_idx),
            )
            conn.execute(
                "UPDATE lottery_windows SET status='settled', settled_at=?, summary_json='{}' WHERE pt_date=? AND window_idx=?",
                (ts, w_day, w_idx),
            )
            return {}

        pools = self._compute_window_bucket_pools_locked(
            conn, draw_ts=draw_ts, buckets=buckets, safety_ratio=cfg["pool_safety_ratio"], ts=ts,
        )
        buckets_by_id = {b["id"]: b for b in buckets}

        pending_apps = conn.execute(
            "SELECT * FROM lottery_applications WHERE pt_date=? AND window_idx=? AND status='pending' ORDER BY id ASC",
            (w_day, w_idx),
        ).fetchall()

        is_final_regular = not is_bonus and self._remaining_pots_locked(conn, draw_ts, ts) == 1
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
                or b_spec is None or bid not in pools
                or bool(urow["is_banned"])
                or str(urow["guild_status"] or "active") != "active"
                or bool(urow["application_frozen"])
                or int(urow["penalty_stacks"] or 0) >= db.FREEZE_PENALTY_STACKS
                or did in active_grant_map
            ):
                conn.execute(
                    "UPDATE lottery_applications SET status='disqualified', note='结算时账号不符合申领条件或已持有有效额度', updated_at=? WHERE id=?",
                    (ts, app_id),
                )
                continue
            if pools[bid]["capacity"]["block_reason"] or pools[bid]["available"] < b_spec["min_claim"]:
                conn.execute("""UPDATE lottery_applications SET status='lost', note='开奖时可发容量不足',
                    updated_at=? WHERE id=?""", (ts, app_id))
                continue
            loss_k = int(urow["daily_loss_streak"] or 0) if str(urow["loss_streak_date"] or "") == w_day else 0
            p_stacks = int(urow["penalty_stacks"] or 0)
            q_req = int(app["requested_quota"])
            w_val = db.compute_applicant_weight(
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

        summary: dict[str, Any] = {}
        all_valid_cands = {}
        rem_by_bucket = {}
        for bid, pinfo in pools.items():
            cands = by_bucket_apps.get(bid, [])
            available = pinfo["available"]
            if pinfo["capacity"]["block_reason"] or available < buckets_by_id[bid]["min_claim"]:
                available = 0  # No cross-pool gifts from an unavailable bucket either.
            drawn, rem_pool = db.run_weighted_bucket_draw(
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
                    rng = db.random.Random(db.hmac.new(
                        seed.encode("utf-8"), f"easter_egg:{kind}:{w_day}:{w_idx}:{bid}".encode("utf-8"),
                        db.hashlib.sha256,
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

        conn.execute(
            "UPDATE lottery_windows SET status='settled', settled_at=?, summary_json=? WHERE pt_date=? AND window_idx=?",
            (ts, db._json_dumps(summary), w_day, w_idx),
        )
        return summary

    def tick_lottery_and_audits(self, *, now: float | None = None, peer_ready: bool = False) -> dict[str, Any]:
        """Reclaim, audit, size and draw in a single authoritative transaction."""
        ts = db.time.time() if now is None else float(now)
        self._maybe_prune_logs(ts)
        pt_today = db.pt_date_key(ts)
        settled_windows: list[tuple[str, int]] = []
        audited = 0

        with self._lock:
            conn = self._connect()
            try:
                cfg = self.get_lottery_config()
                buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
                conn.execute("BEGIN IMMEDIATE")
                self._decay_locked(conn, ts)
                swept = self._sweep_members_locked(conn, ts)
                self._ensure_day_windows_locked(conn, cfg, ts)
                due_rows = conn.execute(
                    "SELECT * FROM lottery_windows WHERE status='pending' AND end_ts<=? ORDER BY end_ts, is_bonus, window_idx",
                    (ts,),
                ).fetchall()
                primary = self.peer.is_draw_primary() and not self.peer.is_fenced
                ready = [
                    w for w in due_rows
                    if (primary or self.peer.can_take_over_draw(ts, w["end_ts"]))
                    and (not self._matrix_refresher or peer_ready or w["manual_override"] == 2)
                ]
                # A synchronous portal read must not commit half of an async draw.
                if ready or (primary and not due_rows):
                    audited = self._reclaim_and_audit_due_grants_locked(conn, ts)
                for w_row in ready:
                    self._settle_single_window_locked(conn, w_row, cfg=cfg, buckets=buckets, ts=ts)
                    settled_windows.append((str(w_row["pt_date"]), int(w_row["window_idx"])))
                conn.commit()
            finally:
                conn.close()
        if swept or settled_windows or audited:
            self.peer.schedule_notify()
        return {"pt_date": pt_today, "bjt_date": bjt_date_key(ts),
                "audited_grants": audited, "settled_windows": settled_windows}

    def admin_open_bonus_window(self, *, duration_minutes: int = 30, label: str = "加开锅", now: float | None = None) -> dict[str, Any]:
        """Immediately open a temporary bonus lottery window using any remaining unallocated daily pool."""
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = bjt_date_key(ts)
        dur = max(1, min(int(duration_minutes), 240)) * 60.0
        end_ts = ts + dur
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                open_row = self._open_window_locked(conn, ts)
                if open_row is not None:
                    raise ValueError(f"当前第 {open_row['window_idx']} 锅正在开放中，无需重复加开。")
                max_idx_row = conn.execute(
                    "SELECT COALESCE(MAX(window_idx), 0) FROM lottery_windows WHERE pt_date=?",
                    (pt_today,),
                ).fetchone()
                next_idx = max(8, int(max_idx_row[0] or 0)) + 1
                seed = db.secrets.token_hex(32)
                shash = db.hashlib.sha256(seed.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT INTO lottery_windows
                    (pt_date, window_idx, label_bjt, start_ts, end_ts, is_bonus, status, server_seed, seed_hash, summary_json, settled_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, 'pending', ?, ?, '{}', 0, ?)
                    """,
                    (pt_today, next_idx, label[:24] or "加开锅", ts, end_ts, seed, shash, ts),
                )
                conn.commit()
                return {"ok": True, "pt_date": pt_today, "window_idx": next_idx, "start_ts": ts, "end_ts": end_ts}
            finally:
                conn.close()

    def admin_window_action(
        self, window_idx: int, action: str, duration_minutes: int = 30, now: float | None = None,
    ) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        day = bjt_date_key(ts)
        if action not in ("open_now", "settle_now") or not 1 <= window_idx < 2**63:
            raise ValueError("无效的窗口或操作")
        cfg = self.get_lottery_config()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                self._ensure_day_windows_locked(conn, cfg, ts)
                previous = self._next_regular_end_locked(conn, ts)
                if action == "open_now":
                    end = ts + max(5, min(180, int(duration_minutes))) * 60
                    cur = conn.execute(
                        """UPDATE lottery_windows SET start_ts=?, end_ts=?, manual_override=1, created_at=?
                           WHERE pt_date=? AND window_idx=? AND status='pending' AND start_ts>?""",
                        (ts, end, ts, day, window_idx, ts),
                    )
                else:
                    opened = self._open_window_locked(conn, ts)
                    if opened and opened["window_idx"] == window_idx:
                        day = opened["pt_date"]
                    cur = conn.execute(
                        """UPDATE lottery_windows SET end_ts=MIN(end_ts, ?), manual_override=2, created_at=?
                           WHERE pt_date=? AND window_idx=? AND status='pending'""",
                        (ts, ts, day, window_idx),
                    )
                if cur.rowcount != 1:
                    raise ValueError("窗口不存在或当前状态不允许此操作")
                changed = conn.execute("""SELECT end_ts FROM lottery_windows
                    WHERE pt_date=? AND window_idx=? AND is_bonus=0""", (day, window_idx)).fetchone()
                if changed and ts <= changed[0] < previous:
                    self._shorten_cycle_locked(conn, changed[0], ts)
                conn.commit()
            finally:
                conn.close()
            # Activity runs the normal due-window settlement at this same timestamp.
            return {"ok": True, "activity": self.get_admin_lottery_activity(now=ts)}

    def admin_force_settle_open_window(self, *, now: float | None = None) -> dict[str, Any]:
        """Close the currently open window immediately and execute the weighted lottery draw right now."""
        ts = db.time.time() if now is None else float(now)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """UPDATE lottery_windows SET end_ts=?, manual_override=2, created_at=?
                       WHERE status='pending' AND start_ts<=? AND end_ts>?""", (ts, ts, ts, ts))
                if conn.execute("""SELECT 1 FROM lottery_windows WHERE status='pending'
                        AND is_bonus=0 AND end_ts=?""", (ts,)).fetchone():
                    self._shorten_cycle_locked(conn, ts, ts)
                conn.commit()
                changed = cur.rowcount
            finally:
                conn.close()
        if changed <= 0:
            raise ValueError("当前没有正在开放的申请窗口可提前开奖。")
        res = self.tick_lottery_and_audits(now=ts)
        return {"ok": True, **res}

    def grant_direct_ticket(
        self,
        discord_id: str,
        bucket_id: str,
        quota: int,
        *,
        window_idx: int = 0,
        expires_at: float = 0.0,
        compensate_from: tuple[str, int] | None = None,
        expire_mode: str | None = None,
        duration_minutes: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Directly issue an active single-model quota ticket (used by admin manual grant & tests)."""
        ts = db.time.time() if now is None else float(now)
        pt_today = db.pt_date_key(ts) if window_idx == 0 else bjt_date_key(ts)
        minutes = int(duration_minutes) if duration_minutes not in (None, "") else None
        expires_at = float(expires_at or 0)
        if expire_mode is None:
            expire_mode = "custom" if expires_at or minutes else "cycle"
        if expire_mode not in ("cycle", "custom"):
            raise ValueError("Invalid expire_mode")
        if isinstance(duration_minutes, bool) or (isinstance(duration_minutes, float) and minutes != duration_minutes):
            raise ValueError("Expected integer minutes")
        if minutes is not None and not 1 <= minutes <= 10080 and (minutes or expire_mode == "custom"):
            raise ValueError("Expected 1-10080 minutes")
        if expires_at and not ts < expires_at <= ts + 10080 * 60:
            raise ValueError("Invalid expires_at")
        if not expires_at and minutes:
            expires_at = ts + minutes * 60.0
        if expire_mode == "custom" and not expires_at:
            raise ValueError("Missing duration")
        manual = int(window_idx) == 0
        did = str(discord_id).strip()
        bid = db.canonicalize_bucket_id(bucket_id)
        if db.is_retired_ai_studio_model(bid):
            raise ValueError(db.MODEL_RETIRED_MESSAGE)
        q = max(1, int(quota))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self.is_pre_blacklisted_locked(conn, did):
                    raise PreBlacklistError()
                if expire_mode == "cycle":
                    self._ensure_day_windows_locked(conn, self.get_lottery_config(), ts)
                    expires_at = self._next_regular_end_locked(conn, ts)
                    minutes = None
                if compensate_from:
                    kind, source_id = compensate_from
                    table = {"applications": "lottery_applications", "grants": "quota_grants"}[kind]
                    if not conn.execute(f"UPDATE {table} SET compensated=1,updated_at=? WHERE id=? AND discord_id=? AND compensated=0",
                                        (ts, source_id, did)).rowcount:
                        raise ValueError("已处理")
                user = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if not user or not bid:
                    raise ValueError("用户不存在或模型为空。")
                if user["is_banned"] or (not self.is_admin_discord(did) and (
                    user["guild_status"] != "active" or user["activated_until"] <= ts
                )):
                    raise ValueError("成员当前已封禁或租约失效。")
                for old in self.active_grants(conn, ts, did):
                    if old["pt_date"] == pt_today and old["window_idx"] == 0 and old["bucket_id"] == bid and manual:
                        continue
                    conn.execute("""UPDATE quota_grants SET status='returned',
                        returned_quota=MAX(0,granted_quota-used_valid-reclaimed_quota-orphaned_locked_quota),
                        returned_eligible=MAX(0,granted_quota-used_valid-reclaimed_quota-orphaned_locked_quota), updated_at=?,
                        audit_status=CASE WHEN window_idx=0 THEN 'exempt_manual' ELSE audit_status END WHERE id=?""",
                        (ts, old["id"]))
                cur = conn.execute(
                    """
                    INSERT INTO quota_grants
                    (pt_date, window_idx, discord_id, bucket_id, granted_quota, used_valid,
                     returned_quota, returned_eligible, junk_strikes, status, audit_status, created_at, updated_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 'active', ?, ?, ?, ?)
                    ON CONFLICT(pt_date,window_idx,discord_id,bucket_id) DO UPDATE SET
                        grant_gen=grant_gen+1, gen_used_offset=used_valid,
                        granted_quota=used_valid+orphaned_locked_quota+excluded.granted_quota,
                        returned_quota=0, returned_eligible=0, reclaimed_quota=0, shortened_exempt=0,
                        status='active', audit_status=excluded.audit_status,
                        updated_at=excluded.updated_at, created_at=excluded.created_at, expires_at=excluded.expires_at
                    WHERE window_idx=0 RETURNING id
                    """,
                    (pt_today, int(window_idx), did, bid, q, "exempt_manual" if manual else "pending", ts, ts, expires_at),
                )
                issued = cur.fetchone()
                if not issued:
                    raise ValueError("该窗口已发票")
                gid = issued[0]
                if bid in self.exhausted_buckets(conn, ts):
                    self._expire_exhausted_locked(conn, bid, db.pt_date_key(ts), ts)
                conn.commit()
                return dict(id=gid, pt_date=pt_today, discord_id=did, bucket_id=bid, granted_quota=q,
                            window_idx=int(window_idx), expires_at=expires_at, is_manual=manual,
                            expire_mode=expire_mode, duration_minutes=minutes or None)
            finally:
                conn.close()

    def submit_or_update_lottery_application(
        self,
        discord_id: str,
        bucket_id: str,
        requested_quota: int,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        if not self.is_lottery_mode_enabled():
            raise ValueError("当前站点未开启分时抽签模式。")
        if self.is_maintenance_closed() and not self.is_admin_discord(discord_id):
            raise ValueError(self.get_maintenance_message())

        did = str(discord_id).strip()
        bid = db.canonicalize_bucket_id(bucket_id)
        q_req = int(requested_quota)
        cfg = self.get_lottery_config()
        buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
        b_map = {b["id"]: b for b in buckets}
        if bid not in b_map:
            raise ValueError(f"不支持的模型系列: {bid}")
        b_spec = b_map[bid]
        min_c = int(b_spec["min_claim"])
        max_c = int(b_spec["max_claim"])
        if q_req < min_c or q_req > max_c:
            raise ValueError(f"「{b_spec['display_name']}」单次申请份额须在 {min_c} ~ {max_c} 次之间。")

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self.is_pre_blacklisted_locked(conn, did):
                    raise PreBlacklistError()
                urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if urow is None:
                    raise ValueError("用户不存在，请重新登录。")
                user = self._row_to_discord_user(urow, now=ts)
                if user["is_banned"] or user["guild_status"] != "active":
                    raise ValueError("你的账号当前处于受限状态，无法参与申领。")
                if not user["activation_active"]:
                    raise ValueError("你的门户饭票周期已到期，请重新登录后再报名。")
                if user["application_frozen"] or user["penalty_stacks"] >= db.FREEZE_PENALTY_STACKS:
                    reason = user["freeze_reason"] or f"累计违规惩罚已达 {user['penalty_stacks']} 层"
                    raise ValueError(f"你的申请窗口权限已被冻结（{reason}），请通过门户下方申诉渠道提交申诉。")

                w_row = self._open_window_locked(conn, ts)
                if w_row is None:
                    raise ValueError("当前不在申请开放窗口期内，请留意门户下一锅开窗倒计时。")
                pt_today = w_row["pt_date"]
                active_g = next(iter(self.active_grants(conn, ts, did, draw_ts=w_row["end_ts"])), None)
                if active_g is not None:
                    rem_g = self.eff_limit(active_g) - active_g["used_valid"]
                    raise ValueError(
                        f"你持有的「{active_g['bucket_id']}」额度在本锅开奖后仍有效（剩余 {rem_g} 次），用完或退回后可报名。"
                    )

                w_idx = int(w_row["window_idx"])
                already_won_this_win = conn.execute(
                    "SELECT id FROM quota_grants WHERE discord_id=? AND pt_date=? AND window_idx=? LIMIT 1",
                    (did, pt_today, w_idx),
                ).fetchone()
                if already_won_this_win is not None:
                    raise ValueError("你在本窗口已领取过一次，请等待下一锅开放。")

                pools = self._compute_window_bucket_pools_locked(
                    conn, draw_ts=w_row["end_ts"], buckets=[b_spec], safety_ratio=cfg["pool_safety_ratio"], ts=ts,
                )
                avail = pools[bid]["available"]
                if pools[bid]["capacity"]["block_reason"] or avail < min_c:
                    raise ValueError(
                        f"「{b_spec['display_name']}」本锅可用池仅剩 {avail} 次（低于最低起申线 {min_c} 次），将自动合并至下一锅，请换选其他模型。"
                    )
                if q_req > avail:
                    raise ValueError(
                        f"「{b_spec['display_name']}」本锅可用池共 {avail} 次，请将申请次数调低至 {min_c} ~ {avail} 次之间。"
                    )

                w_preview = db.compute_applicant_weight(
                    requested_quota=q_req,
                    min_claim=min_c,
                    alpha=cfg["weight_alpha"],
                    loss_streak=urow["daily_loss_streak"] if urow["loss_streak_date"] == pt_today else 0,
                    pity_multiplier=cfg["pity_multiplier"],
                    penalty_stacks=user["penalty_stacks"],
                    penalty_factor=cfg["penalty_factor"],
                )
                conn.execute(
                    """
                    INSERT INTO lottery_applications
                    (pt_date, window_idx, discord_id, bucket_id, requested_quota, weight_preview, status, note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', '', ?, ?)
                    ON CONFLICT(pt_date, window_idx, discord_id) DO UPDATE SET
                        bucket_id=excluded.bucket_id,
                        requested_quota=excluded.requested_quota,
                        weight_preview=excluded.weight_preview,
                        status='pending',
                        note='',
                        updated_at=excluded.updated_at
                    """,
                    (pt_today, w_idx, did, bid, q_req, round(w_preview, 4), ts, ts),
                )
                conn.commit()
            finally:
                conn.close()
        return {
            "ok": True,
            "message": f"已登记第 {w_idx} 锅「{b_spec['display_name']}」{q_req} 次抽签志愿（关窗截止自动摇号开奖，截止前可随时修改）。",
            "window_idx": w_idx,
            "bucket_id": bid,
            "requested_quota": q_req,
            "weight_preview": round(w_preview, 4),
        }

    def cancel_lottery_application(self, discord_id: str, *, now: float | None = None) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                w_row = self._open_window_locked(conn, ts)
                if w_row is None:
                    raise ValueError("当前申请窗口已关闭，无法撤回。")
                pt_today = w_row["pt_date"]
                cur = conn.execute(
                    """
                    UPDATE lottery_applications
                    SET status='cancelled', updated_at=?
                    WHERE pt_date=? AND window_idx=? AND discord_id=? AND status='pending'
                    """,
                    (ts, pt_today, int(w_row["window_idx"]), did),
                )
                if cur.rowcount:
                    self.peer.tombstone(conn, "lottery_app", f"{pt_today}:{w_row['window_idx']}:{did}", ts)
                conn.commit()
                if cur.rowcount <= 0:
                    raise ValueError("当前窗口没有待开奖的申请单。")
                return {"ok": True, "message": "已撤回本锅抽签申请。"}
            finally:
                conn.close()

    def release_active_grant(self, discord_id: str, *, grant_id: int | None = None,
                             now: float | None = None) -> dict[str, Any]:
        """Voluntarily return remaining unused quota back to the daily pool."""
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                grants = self.active_grants(conn, ts, did, include_paused=grant_id is not None)
                g_row = next((g for g in grants if grant_id is None or g["id"] == grant_id), None)
                if g_row is None:
                    raise ValueError("当前没有正在持有的有效模型额度。")
                gid = int(g_row["id"])
                if self.has_grant_inflight(gid, conn=conn):
                    raise ValueError("当前有正在生成中的请求尚未结束，请等待对话完成后再退回。")
                rem = max(0, self.eff_limit(g_row) - g_row["used_valid"])
                if rem <= 0:
                    conn.execute("UPDATE quota_grants SET status='exhausted', updated_at=? WHERE id=?", (ts, gid))
                    conn.commit()
                    return {"ok": True, "returned": 0, "exempt": True, "message": "额度已用完，无需退回。"}

                preview = self.release_preview(g_row, ts, conn=conn)
                if not preview["can_release"]:
                    raise ValueError(preview["hint"])
                exempt = preview["is_exempt"]
                new_ret = int(g_row["returned_quota"]) + rem
                new_elig = int(g_row["returned_eligible"]) + (rem if exempt else 0)
                audit = ("exempt_manual" if int(g_row["window_idx"] or 0) == 0
                         else ("exempt_returned" if exempt else g_row["audit_status"]))
                conn.execute(
                    """
                    UPDATE quota_grants
                    SET audit_status=?,
                        status='returned', returned_quota=?, returned_eligible=?, updated_at=?
                    WHERE id=?
                    """,
                    (audit, new_ret, new_elig, ts, gid),
                )
                conn.commit()
                return {"ok": True, "returned": rem, "exempt": exempt, "message": preview["hint"]}
            finally:
                conn.close()

    def submit_penalty_appeal(self, discord_id: str, user_reason: str, *, now: float | None = None) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        did = str(discord_id).strip()
        reason = (user_reason or "").strip()
        if len(reason) < 6:
            raise ValueError("请填写至少 6 个字的申诉情况说明。")
        if len(reason) > 800:
            reason = reason[:800]

        with self._lock:
            conn = self._connect()
            try:
                urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if urow is None:
                    raise ValueError("用户不存在。")
                stacks = int(urow["penalty_stacks"] or 0)
                frozen = bool(urow["application_frozen"] or stacks >= db.FREEZE_PENALTY_STACKS)
                kind = "ban" if urow["is_banned"] else "penalty"
                if kind == "ban" and ts >= urow["ban_expires_at"]:
                    raise ValueError("封禁申诉期已结束。")
                if kind == "penalty" and stacks <= 0 and not frozen:
                    raise ValueError("你的账号当前没有任何惩罚 DEBUFF 或限制，无需提交申诉。")

                pending = conn.execute(
                    "SELECT id FROM penalty_appeals WHERE discord_id=? AND status='pending' AND appeal_type=? LIMIT 1",
                    (did, kind),
                ).fetchone()
                if pending is not None:
                    raise ValueError("你已有 1 条正在等待管理员审核的申诉工单，请耐心等待处理结果。")

                ev_rows = conn.execute(
                    "SELECT reason_code, delta_stacks, stacks_after, snapshot, created_at FROM penalty_events WHERE discord_id=? ORDER BY id DESC LIMIT 8",
                    (did,),
                ).fetchall()
                snap = [
                    {
                        "reason_code": r["reason_code"],
                        "delta_stacks": int(r["delta_stacks"]),
                        "stacks_after": int(r["stacks_after"]),
                        "snapshot": r["snapshot"],
                        "created_at": float(r["created_at"]),
                    }
                    for r in ev_rows
                ]
                cur = conn.execute(
                    """
                    INSERT INTO penalty_appeals
                    (uid, discord_id, stacks_at_submit, frozen_at_submit, user_reason, events_snapshot_json, status, admin_reply, resolved_at, created_at, appeal_type, ban_reason_snapshot)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', '', 0, ?, ?, ?)
                    """,
                    (db.uuid.uuid4().hex, did, stacks, 1 if frozen else 0, reason, db._json_dumps(snap), ts,
                     kind, urow["ban_reason"] if kind == "ban" else ""),
                )
                conn.commit()
                return {
                    "ok": True,
                    "appeal_id": int(cur.lastrowid or 0),
                    "appeal_type": kind,
                    "message": "申诉已提交，管理员审核后结果将直接显示在门户页。",
                }
            finally:
                conn.close()

    def list_penalty_appeals(
        self,
        *,
        status: str = "all",
        discord_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            clauses.append("a.status = ?")
            params.append(status)
        if discord_id:
            clauses.append("a.discord_id = ?")
            params.append(discord_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 300))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"""
                    SELECT a.*, u.username, u.global_name, u.avatar,
                           u.penalty_stacks AS current_stacks, u.application_frozen AS current_frozen
                    FROM penalty_appeals a
                    LEFT JOIN discord_users u ON u.discord_id = a.discord_id
                    {where}
                    ORDER BY CASE WHEN a.status='pending' THEN 0 ELSE 1 END ASC, a.created_at DESC
                    LIMIT ?
                    """,
                    (*params, lim),
                ).fetchall()
                return [
                    {
                        "id": int(r["id"]),
                        "discord_id": r["discord_id"],
                        "username": r["username"] or "",
                        "global_name": r["global_name"] or "",
                        "avatar": r["avatar"] or "",
                        "avatar_url": f"/__zy/admin/avatar/{r['avatar']}" if r["avatar"] and _AVATAR.fullmatch(r["avatar"]) else "",
                        "appeal_type": r["appeal_type"],
                        "ban_reason_snapshot": r["ban_reason_snapshot"],
                        "stacks_at_submit": int(r["stacks_at_submit"]),
                        "frozen_at_submit": bool(r["frozen_at_submit"]),
                        "current_stacks": int(r["current_stacks"] or 0),
                        "current_frozen": bool(r["current_frozen"] or int(r["current_stacks"] or 0) >= db.FREEZE_PENALTY_STACKS),
                        "user_reason": r["user_reason"],
                        "events_snapshot": db._json_loads(r["events_snapshot_json"], []),
                        "status": r["status"],
                        "admin_reply": r["admin_reply"],
                        "resolved_at": float(r["resolved_at"] or 0.0),
                        "created_at": float(r["created_at"]),
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def resolve_penalty_appeal(
        self,
        appeal_id: int,
        *,
        decision: str,
        reduce_by: int = 1,
        admin_reply: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        pt_today = db.pt_date_key(ts)
        dec = (decision or "").strip().lower()
        reply = (admin_reply or "").strip()[:500]

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                arow = conn.execute("SELECT * FROM penalty_appeals WHERE id=?", (int(appeal_id),)).fetchone()
                if arow is None:
                    raise ValueError("申诉工单不存在")
                if arow["status"] != "pending":
                    raise ValueError("该工单已处理。")
                did = str(arow["discord_id"])
                urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                cur_stacks = int(urow["penalty_stacks"] or 0) if urow else 0

                if arow["appeal_type"] == "ban":
                    if not urow or not urow["is_banned"]:
                        raise ValueError("该账号已不处于封禁状态。")
                    if dec in ("clear", "unban"):
                        self._unban_locked(conn, did, ts)
                        new_status = "approved"
                    elif dec == "reject":
                        self._delete_member_locked(conn, did, ts, count_ban=True)
                        new_status = "rejected"
                    else:
                        raise ValueError("封禁申诉仅支持 unban / clear / reject")
                elif dec not in ("clear", "reduce", "reject"):
                    raise ValueError("decision 必须为 clear / reduce / reject")
                elif dec == "clear":
                    new_status = "approved"
                    self._apply_penalty_delta_locked(conn, discord_id=did, pt_date=pt_today,
                        reason_code="appeal_resolved", delta_stacks=-4, snapshot="申诉通过：" + reply, ts=ts)
                elif dec == "reduce":
                    new_status = "reduced"
                    step = max(1, int(reduce_by))
                    if urow is not None or arow["appeal_type"] == "penalty":
                        self._apply_penalty_delta_locked(
                            conn,
                            discord_id=did,
                            pt_date=pt_today,
                            reason_code="appeal_resolved",
                            delta_stacks=-step,
                            snapshot=f"申诉部分减免：减轻 {step} 层惩罚。{reply}",
                            ts=ts,
                        )
                else:
                    new_status = "rejected"

                conn.execute(
                    "UPDATE penalty_appeals SET status=?, admin_reply=?, resolved_at=? WHERE id=?",
                    (new_status, reply, ts, int(appeal_id)),
                )
                conn.commit()
            finally:
                conn.close()
        self.peer.schedule_notify()
        items = self.list_penalty_appeals(discord_id=did, limit=5)
        matched = next((x for x in items if x["id"] == int(appeal_id)), None)
        return {"ok": True, "appeal": matched, "user": self.get_discord_user(did)}

    def get_portal_lottery_state(self, discord_id: str | None = None, *, now: float | None = None) -> dict[str, Any]:
        """Return Beijing schedule, live draw capacity and personal grant state."""
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = bjt_date_key(ts)
        cfg = self.get_lottery_config()
        buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
        b_name_map = {b["id"]: b["display_name"] for b in buckets}

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN")
                w_rows = conn.execute("""SELECT * FROM lottery_windows WHERE pt_date=?
                    OR (pt_date<? AND status='pending' AND start_ts<=? AND end_ts>?)
                    OR (pt_date>? AND status='pending')
                    ORDER BY start_ts, window_idx""", (pt_today, pt_today, ts, ts, pt_today)).fetchall()

                windows_out: list[dict[str, Any]] = []
                current_open: dict[str, Any] | None = None
                next_upcoming: dict[str, Any] | None = None

                for r in w_rows:
                    w_idx = int(r["window_idx"])
                    s_ts = float(r["start_ts"])
                    e_ts = float(r["end_ts"])
                    st_db = str(r["status"])
                    if st_db == "settled" or ts >= e_ts:
                        live_state = "closed"
                    elif ts >= s_ts:
                        live_state = "open"
                    else:
                        live_state = "upcoming"
                    item = {
                        "bjt_date": r["pt_date"],
                        "window_idx": w_idx,
                        "label_bjt": r["label_bjt"],
                        "is_bonus": bool(r["is_bonus"]),
                        "start_ts": s_ts,
                        "end_ts": e_ts,
                        "state": live_state,
                        "settled": st_db == "settled",
                        "seed_hash": r["seed_hash"],
                        "server_seed": r["server_seed"] if st_db == "settled" else None,
                        "summary": db._json_loads(r["summary_json"], {}),
                        "remaining_seconds": max(0, int(e_ts - ts)) if live_state == "open" else 0,
                        "seconds_until_open": max(0, int(s_ts - ts)) if live_state == "upcoming" else 0,
                    }
                    if r["pt_date"] <= pt_today:
                        windows_out.append(item)
                    # A manually opened window can overlap the automatic schedule.
                    if live_state == "open" and (current_open is None or s_ts > current_open["start_ts"]):
                        current_open = item
                    elif live_state == "upcoming" and next_upcoming is None:
                        next_upcoming = item

                if current_open:
                    current_open["expires_at"] = self._next_regular_end_locked(conn, current_open["end_ts"])
                next_regular_end_ts = self._next_regular_end_locked(conn, ts)
                target_win = current_open or next_upcoming
                t_idx = target_win["window_idx"] if target_win else 0
                target_day = target_win["bjt_date"] if target_win else pt_today
                day_settled = target_win is None
                pools_calc = self._compute_window_bucket_pools_locked(
                    conn, draw_ts=target_win["end_ts"] if target_win else ts,
                    buckets=buckets, safety_ratio=cfg["pool_safety_ratio"], ts=ts,
                )

                agg_rows = conn.execute(
                    """
                    SELECT bucket_id, COUNT(*) AS cnt, COALESCE(SUM(requested_quota), 0) AS req_sum
                    FROM lottery_applications
                    WHERE pt_date=? AND window_idx=? AND status='pending'
                    GROUP BY bucket_id
                    """,
                    (target_day, t_idx),
                ).fetchall()
                agg_map = {str(r["bucket_id"]): (int(r["cnt"] or 0), int(r["req_sum"] or 0)) for r in agg_rows}

                pools_out = []
                for b in buckets:
                    bid = b["id"]
                    pinfo = pools_calc[bid]
                    avail = pinfo["daily_remaining" if day_settled else "available"]
                    app_cnt, req_sum = agg_map.get(bid, (0, 0))
                    min_c = int(b["min_claim"])
                    max_c = int(b["max_claim"])
                    if pinfo["capacity"]["block_reason"]:
                        reason = pinfo["capacity"]["block_reason"]
                    elif day_settled:
                        reason = "day_settled"
                    elif avail < min_c:
                        reason = "insufficient_pool"
                    else:
                        reason = "open" if current_open is not None else "upcoming_window"
                    demand_ratio = round(req_sum / float(avail), 2) if avail > 0 else (99.0 if req_sum > 0 else 0.0)
                    pools_out.append(
                        {
                            **pinfo["capacity"],
                            "id": bid,
                            "display_name": b["display_name"],
                            "min_claim": min_c,
                            "max_claim": max_c,
                            "effective_max_claim": min(max_c, avail) if not day_settled and avail >= min_c else 0,
                            "raw_upstream_cap": pinfo["raw_daily"],
                            "raw_daily_pool": pinfo["raw_daily"],
                            "manual_reserved": pinfo["manual_reserved"],
                            "manual_reserved_quota": pinfo["manual_reserved"],
                            "daily_pool_remaining": pinfo["daily_pool_remaining"],
                            "daily_remaining": pinfo["daily_remaining"],
                            "block_reason": reason,
                            "daily_pool_total": int(pinfo.get("daily_total", 0)),
                            "window_base_share": int(pinfo.get("base_share", 0)),
                            "rollover_from_prev": 0 if day_settled else pinfo["rollover"],
                            "rem_pots": pinfo["rem_pots"],
                            "window_pool_available": avail,
                            "applicants_count": app_cnt,
                            "requested_sum": req_sum,
                            "demand_ratio": demand_ratio,
                            "can_apply": reason == "open",
                        }
                    )

                has_later_window_today = bool(target_win and target_day == pt_today)

                my_status: dict[str, Any] | None = None
                if discord_id:
                    did = str(discord_id).strip()
                    urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                    if urow is not None:
                        u = self._row_to_discord_user(urow, now=ts)
                        losses = urow["daily_loss_streak"] if urow["loss_streak_date"] == target_day else 0
                        mult = (cfg["pity_multiplier"] ** losses) * (
                            cfg["penalty_factor"] ** u["penalty_stacks"]
                        )
                        grants = self.active_grants(conn, ts, did, include_paused=True)
                        paused = self.exhausted_buckets(conn, ts)
                        usable = [g for g in grants if g["bucket_id"] not in paused]
                        g_row = next(iter(usable), None)
                        blocked = any(g["expires_at"] <= 0 or g["expires_at"] > target_win["end_ts"]
                                      for g in usable) if target_win else bool(usable)
                        eligible = (not blocked and not u["application_frozen"] and not u["is_banned"]
                                    and u["guild_status"] == "active" and u["activation_active"]
                                    and u["penalty_stacks"] < db.FREEZE_PENALTY_STACKS)
                        for pool in pools_out:
                            pool["can_apply"] = pool["can_apply"] and eligible
                        can_apply = any(pool["can_apply"] for pool in pools_out)
                        can_apply_early = bool(usable and can_apply)
                        paused_grants = [dict(id=g["id"], bucket_id=g["bucket_id"], expires_at=g["expires_at"],
                                              remaining=self.eff_limit(g)-g["used_valid"])
                                         for g in grants if g["bucket_id"] in paused]
                        active_grant = None
                        if g_row is not None:
                            eff_g = self.eff_limit(g_row)
                            used_g = int(g_row["used_valid"])
                            rem_g = max(0, eff_g - used_g)
                            if rem_g > 0:
                                preview = self.release_preview(g_row, ts, conn=conn)
                                active_grant = {
                                    "expires_at": float(g_row["expires_at"] or 0),
                                    "can_apply_early": can_apply_early,
                                    "shortened_exempt": bool(g_row["shortened_exempt"]),
                                    "is_manual": int(g_row["window_idx"]) == 0,
                                    "id": int(g_row["id"]),
                                    "window_idx": int(g_row["window_idx"]),
                                    "bucket_id": g_row["bucket_id"],
                                    "display_name": b_name_map.get(g_row["bucket_id"], g_row["bucket_id"]),
                                    "granted_quota": eff_g,
                                    "easter_egg_quota": int(g_row["easter_egg_quota"] or 0),
                                    "used_valid": used_g,
                                    "calls_valid": g_row["calls_valid"],
                                    "remaining": rem_g,
                                    "junk_strikes": int(g_row["junk_strikes"] or 0),
                                    "early_return_exempt": preview["is_exempt"],
                                    "release_preview": preview,
                                }
                        win = conn.execute("""
                            SELECT g.window_idx, g.bucket_id, g.granted_quota, g.easter_egg_quota,
                                   g.status, g.audit_status, g.expires_at, g.created_at, w.label_bjt, w.settled_at
                            FROM quota_grants g LEFT JOIN lottery_windows w
                              ON w.pt_date=g.pt_date AND w.window_idx=g.window_idx
                            WHERE g.discord_id=? AND (g.pt_date=? OR (g.status='active' AND g.expires_at>?)
                                OR (g.status IN ('expired_upstream_exhausted','expired_reclaimed') AND g.updated_at>=?))
                              AND g.status IN ('active','exhausted','returned','expired_upstream_exhausted','expired_reclaimed')
                              AND g.audit_status != 'exempt_retired'
                            ORDER BY g.created_at DESC, g.id DESC LIMIT 1
                        """, (did, pt_today, ts, db.next_pt_midnight_ts(ts-86400))).fetchone()
                        latest_win_notice = None
                        if win:
                            bid = win["bucket_id"]
                            latest_win_notice = dict(
                                status=win["status"], audit_status=win["audit_status"],
                                window_idx=win["window_idx"],
                                expires_at=float(win["expires_at"] or 0), is_manual=int(win["window_idx"]) == 0,
                                label_bjt=win["label_bjt"] or ("管理员直发" if win["window_idx"] == 0 else ""),
                                bucket_id=bid, display_name=b_name_map.get(bid, bid),
                                granted_quota=win["granted_quota"], easter_egg_quota=win["easter_egg_quota"] or 0,
                                settled_at=win["settled_at"] or win["created_at"],
                            )
                        cur_app = None
                        if current_open is not None:
                            arow = conn.execute(
                                """
                                SELECT * FROM lottery_applications
                                WHERE pt_date=? AND window_idx=? AND discord_id=? AND status='pending'
                                LIMIT 1
                                """,
                                (target_day, int(current_open["window_idx"]), did),
                            ).fetchone()
                            if arow is not None:
                                cur_app = {
                                    "window_idx": int(arow["window_idx"]),
                                    "bucket_id": arow["bucket_id"],
                                    "display_name": b_name_map.get(arow["bucket_id"], arow["bucket_id"]),
                                    "requested_quota": int(arow["requested_quota"]),
                                    "weight_preview": float(arow["weight_preview"]),
                                    "updated_at": float(arow["updated_at"]),
                                }
                        hist_apps = conn.execute(
                            """
                            SELECT a.window_idx, a.bucket_id, a.requested_quota, a.granted_quota,
                                   a.final_weight, a.status, a.note, a.updated_at, g.status AS grant_status
                            FROM lottery_applications a
                            LEFT JOIN quota_grants g
                              ON g.pt_date=a.pt_date AND g.window_idx=a.window_idx AND g.discord_id=a.discord_id AND g.bucket_id=a.bucket_id
                            WHERE a.pt_date IN (?, ?) AND a.discord_id=? AND a.status != 'pending'
                            ORDER BY a.window_idx DESC, a.id DESC
                            """,
                            (pt_today, target_day, did),
                        ).fetchall()
                        pen_rows = conn.execute(
                            "SELECT reason_code, delta_stacks, stacks_after, snapshot, created_at FROM penalty_events WHERE discord_id=? ORDER BY id DESC LIMIT 6",
                            (did,),
                        ).fetchall()
                        my_status = {
                            "penalty_stacks": u["penalty_stacks"],
                            "application_frozen": u["application_frozen"],
                            "freeze_reason": u["freeze_reason"],
                            "daily_loss_streak": losses,
                            "expires_at": active_grant["expires_at"] if active_grant else None,
                            "can_apply": can_apply,
                            "can_apply_early": can_apply_early,
                            "blocked_by_active_grant": blocked,
                            "user_weight_multiplier": round(mult, 4),
                            "latest_win_notice": latest_win_notice,
                            "active_grant": active_grant,
                            "paused_grants": paused_grants,
                            "current_application": cur_app,
                            "today_history": [
                                {
                                    "window_idx": int(hr["window_idx"]),
                                    "bucket_id": hr["bucket_id"],
                                    "display_name": b_name_map.get(hr["bucket_id"], hr["bucket_id"]),
                                    "requested_quota": int(hr["requested_quota"]),
                                    "granted_quota": int(hr["granted_quota"]),
                                    "final_weight": float(hr["final_weight"]),
                                    "status": hr["status"],
                                    "grant_status": hr["grant_status"] or "",
                                    "note": hr["note"],
                                    "updated_at": float(hr["updated_at"]),
                                }
                                for hr in hist_apps
                            ],
                            "recent_penalties": [
                                {
                                    "reason_code": pr["reason_code"],
                                    "delta_stacks": int(pr["delta_stacks"]),
                                    "stacks_after": int(pr["stacks_after"]),
                                    "snapshot": pr["snapshot"],
                                    "created_at": float(pr["created_at"]),
                                }
                                for pr in pen_rows
                            ],
                            "appeals": self.list_penalty_appeals(discord_id=did, limit=3),
                        }
            finally:
                conn.close()

        return {
            "lottery_mode_enabled": cfg["enabled"],
            **db.quota_clock(ts),
            "server_now": ts,
            "config": cfg,
            "current_open_window": current_open,
            "next_window": next_upcoming,
            "next_regular_end_ts": next_regular_end_ts,
            "target_pool_window_idx": t_idx,
            "target_pool_bjt_date": target_day,
            "has_later_window_today": has_later_window_today,
            "windows": windows_out,
            "pools": pools_out,
            "my_status": my_status,
        }

    def arena_avatar_url(self, avatar: str) -> str:
        with db.closing(self._connect()) as conn:
            row = conn.execute("SELECT discord_id FROM discord_users WHERE avatar=? UNION ALL SELECT discord_id FROM user_standing_ledger WHERE avatar=? LIMIT 1", (avatar, avatar)).fetchone()
        if not row or not avatar:
            return ""
        import os
        cdn_base = os.environ.get("DISCORD_CDN_BASE", "https://cdn.discordapp.com").rstrip("/")
        ext = "gif" if avatar.startswith("a_") else "png"
        return f"{cdn_base}/avatars/{row[0]}/{avatar}.{ext}?size=128"

    def get_lottery_arena(self, viewer_did: str, *, sim_bucket: str = "", sim_quota: int = 0,
                          now: float | None = None) -> dict[str, Any]:
        ts = db.time.time() if now is None else now
        viewer = str(viewer_did)
        state = self.get_portal_lottery_state(viewer, now=ts)
        day, opened = state["target_pool_bjt_date"], state["current_open_window"]
        idx = opened["window_idx"] if opened else -1
        cfg = state["config"]
        me = state["my_status"] or {}
        names = {p["id"]: p["display_name"] for p in state["pools"]}
        # Take one read snapshot. No DB lock is held during the simulations.
        with db.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            users = {u["discord_id"]: u for u in conn.execute("""
                SELECT discord_id, username, global_name, avatar, daily_loss_streak, loss_streak_date,
                       penalty_stacks, application_frozen, guild_status, is_banned FROM discord_users""")}
            active = {g["discord_id"] for g in self.active_grants(
                conn, ts, draw_ts=opened["end_ts"] if opened else None)}
            pending = conn.execute("""SELECT discord_id,bucket_id,requested_quota,updated_at
                FROM lottery_applications WHERE pt_date=? AND window_idx=? AND status='pending'
                ORDER BY discord_id""", (day, idx)).fetchall()
        def losses(did):
            u = users.get(did)
            return min(10, max(0, u["daily_loss_streak"])) if u and u["loss_streak_date"] == day else 0

        def pity(did):
            return round(cfg["pity_multiplier"] ** losses(did), 2)

        def weight(did, quota, minimum):
            return db.compute_applicant_weight(
                requested_quota=quota, min_claim=minimum, alpha=cfg["weight_alpha"],
                loss_streak=losses(did), pity_multiplier=cfg["pity_multiplier"],
                penalty_stacks=users[did]["penalty_stacks"], penalty_factor=cfg["penalty_factor"])

        def public(did):
            res = identity(users.get(did) or {"discord_id": did}, False)
            if res.get("avatar_url"):
                token = res["avatar_url"].rsplit("/", 1)[-1]
                res["avatar_url"] = f"/api/portal/lottery/arena/avatar/{token}"
            return res

        mine = dict(applied=False, bucket_id="", bucket_name="", requested_quota=0, weight=0.0,
                    expires_at=me.get("expires_at"), can_apply_early=me.get("can_apply_early", False),
                    win_prob_pct=0.0, pity_multiplier_effective=pity(viewer),
                    daily_loss_streak=losses(viewer), penalty_stacks=me.get("penalty_stacks", 0))
        mine["penalty_factor"] = cfg["penalty_factor"] ** mine["penalty_stacks"]
        mine["effective_weight_multiplier"] = pity(viewer) * mine["penalty_factor"]
        peer_band = dict(active=False, bucket_id="", my_win_probability=0.0,
                         total_in_band=0, hidden_by_crowd=False, rivals=[])
        by_bucket = {}
        for row in pending:
            did = row["discord_id"]
            u = users.get(did)
            if (u and did not in active and not u["is_banned"] and u["guild_status"] == "active"
                    and not u["application_frozen"] and u["penalty_stacks"] < db.FREEZE_PENALTY_STACKS):
                by_bucket.setdefault(row["bucket_id"], []).append(dict(row))
        simulation = None
        pools = []
        for pool in state["pools"]:
            bid, minimum = pool["id"], pool["min_claim"]
            avail, maximum = pool["window_pool_available"], pool["effective_max_claim"]
            apps = by_bucket.get(bid, [])
            for app in apps:
                app["weight"] = weight(app["discord_id"], app["requested_quota"], minimum)
            own = next((a for a in apps if a["discord_id"] == viewer), None)
            if opened is not None and own:
                odds = db.estimate_bucket_win_probabilities(avail, apps)
                my_prob = odds[viewer]
                mine.update(applied=True, bucket_id=bid, bucket_name=names[bid],
                            requested_quota=own["requested_quota"], weight=round(own["weight"], 6),
                            win_prob_pct=my_prob)
                band = [a for a in apps if a["discord_id"] != viewer
                        and abs(odds[a["discord_id"]] - my_prob) <= 10.0 + 1e-9]
                peer_band.update(active=True, bucket_id=bid, my_win_probability=my_prob,
                                 total_in_band=len(band), hidden_by_crowd=len(band) > 25)
                if len(band) <= 25:
                    band.sort(key=lambda a: abs(odds[a["discord_id"]] - my_prob))
                    for app in band:
                        did = app["discord_id"]
                        peer_band["rivals"].append(dict(**public(did), requested_quota=app["requested_quota"],
                                                        win_probability=odds[did]))
            def preview(quota):
                if not pool["can_apply"] or viewer not in users or not minimum <= quota <= maximum:
                    return 0.0
                return db.simulate_single_candidate_prob(avail, apps, viewer_did=viewer,
                    sim_quota=quota, sim_weight=weight(viewer, quota, minimum))

            demand = sum(a["requested_quota"] for a in apps)
            d_ratio = round(demand / avail, 2) if avail else (99.0 if demand else 0.0)
            pools.append({**pool, "id": bid, "display_name": names[bid], "min_claim": minimum,
                          "max_claim": pool["max_claim"], "effective_max_claim": maximum,
                          "pool_available": avail, "window_pool_available": avail,
                          "block_reason": pool["block_reason"],
                          "applicants_count": len(apps), "requested_sum": demand, "total_requested": demand,
                          "demand_ratio": d_ratio, "crowding_ratio": d_ratio,
                          "entry_prob_at_min_pct": preview(minimum),
                          "entry_prob_at_mid_pct": preview((minimum+maximum)//2),
                          "can_apply": bool(pool["can_apply"] and cfg["enabled"] and viewer not in active)})
            if sim_bucket == bid and sim_quota > 0:
                valid = pool["can_apply"] and minimum <= sim_quota <= maximum and viewer in users
                simulation = dict(bucket_id=bid, bucket_name=names[bid], requested_quota=sim_quota,
                                  weight=round(weight(viewer, sim_quota, minimum), 6) if valid else 0.0,
                                  win_prob_pct=preview(sim_quota), valid=valid)

        return dict(ok=True, **db.quota_clock(ts), window_open=bool(opened), window=opened,
                    penalty_factor=mine["penalty_factor"], effective_weight_multiplier=mine["effective_weight_multiplier"],
                    pools=pools, my_application=mine if mine["applied"] else None, my_state=mine,
                    simulation=simulation, sim_win_prob_pct=simulation["win_prob_pct"] if simulation else None,
                    peer_band=peer_band)
    def get_admin_lottery_activity(self, *, now: float | None = None) -> dict[str, Any]:
        """Return today's lottery state plus recent applications and active grants for Admin inspection."""
        ts = db.time.time() if now is None else float(now)
        state = self.get_portal_lottery_state(None, now=ts)
        pt_today = state["bjt_date"]
        with self._lock:
            conn = self._connect()
            try:
                apps = conn.execute(
                    """
                    SELECT a.*, u.username, u.global_name, u.avatar, u.penalty_stacks
                    FROM lottery_applications a
                    LEFT JOIN discord_users u ON u.discord_id = a.discord_id
                    WHERE a.pt_date = ? OR (a.pt_date=? AND a.status='pending')
                    ORDER BY a.window_idx DESC, a.updated_at DESC
                    LIMIT 150
                    """,
                    (pt_today, state["target_pool_bjt_date"]),
                ).fetchall()
                grants = conn.execute(
                    """
                    SELECT g.*, u.username, u.global_name, u.avatar
                    FROM quota_grants g
                    LEFT JOIN discord_users u ON u.discord_id = g.discord_id
                    WHERE g.pt_date = ? OR (g.status='active' AND g.expires_at > ?)
                       OR (g.window_idx=0 AND g.pt_date=?)
                    ORDER BY g.id DESC
                    LIMIT 150
                    """,
                    (pt_today, ts, state["pt_date"]),
                ).fetchall()
            finally:
                conn.close()
        return {
            **state,
            "today_applications": [
                {
                    "id": int(r["id"]),
                    "window_idx": int(r["window_idx"]),
                    "discord_id": r["discord_id"],
                    "username": r["username"] or "",
                    "global_name": r["global_name"] or "",
                    "avatar": r["avatar"] or "",
                    "avatar_url": f"/__zy/admin/avatar/{r['avatar']}" if r["avatar"] and _AVATAR.fullmatch(r["avatar"]) else "",
                    "penalty_stacks": int(r["penalty_stacks"] or 0),
                    "bucket_id": r["bucket_id"],
                    "requested_quota": int(r["requested_quota"]),
                    "weight_preview": float(r["weight_preview"]),
                    "final_weight": float(r["final_weight"]),
                    "granted_quota": int(r["granted_quota"]),
                    "status": r["status"],
                    "updated_at": float(r["updated_at"]),
                }
                for r in apps
            ],
            "today_grants": [
                {
                    "id": int(r["id"]),
                    "expires_at": float(r["expires_at"] or 0),
                    "is_manual": int(r["window_idx"]) == 0,
                    "window_idx": int(r["window_idx"]),
                    "discord_id": r["discord_id"],
                    "username": r["username"] or "",
                    "global_name": r["global_name"] or "",
                    "avatar": r["avatar"] or "",
                    "avatar_url": f"/__zy/admin/avatar/{r['avatar']}" if r["avatar"] and _AVATAR.fullmatch(r["avatar"]) else "",
                    "bucket_id": r["bucket_id"],
                    "granted_quota": int(r["granted_quota"]),
                    "used_valid": int(r["used_valid"]),
                    "returned_quota": int(r["returned_quota"]),
                    "returned_eligible": int(r["returned_eligible"]),
                    "reclaimed_quota": r["reclaimed_quota"],
                    "shortened_exempt": bool(r["shortened_exempt"]),
                    "audit_status": r["audit_status"],
                    "junk_strikes": int(r["junk_strikes"] or 0),
                    "status": r["status"],
                    "updated_at": float(r["updated_at"]),
                }
                for r in grants
            ],
        }
