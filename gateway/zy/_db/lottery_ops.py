"""Lottery window administration, applications, grants and appeals."""
from __future__ import annotations

from datetime import date
from typing import Any


class WindowChangedError(ValueError):
    pass


def _expected_window(pt_date: str | None, window_idx: int | None) -> tuple[str, int] | None:
    if pt_date is None and window_idx is None:
        return None
    if isinstance(pt_date, str) and type(window_idx) is int:
        try:
            if date.fromisoformat(pt_date).isoformat() == pt_date:
                return pt_date, window_idx
        except ValueError:
            pass
    raise ValueError("无效的预期摇号锅次参数")


def _check_expected_window(w_row: Any, expected: tuple[str, int] | None) -> None:
    if expected is not None and (
        w_row is None or (str(w_row["pt_date"]), int(w_row["window_idx"])) != expected
    ):
        raise WindowChangedError("当前摇号锅次已切换或已关窗，请确认新锅次后重新操作。")


class LotteryOpsMixin:
    @staticmethod
    def _grant_label(window_idx, label=""):
        if window_idx < 0:
            return "系统退票补偿"
        return label or ("管理员直发" if window_idx == 0 else "")

    def admin_open_bonus_window(self, *, duration_minutes: int = 30, label: str = "加开锅", now: float | None = None) -> dict[str, Any]:
        """Immediately open a temporary bonus lottery window using any remaining unallocated daily pool."""
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = _lottery.bjt_date_key(ts)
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
                seed = _lottery.db.secrets.token_hex(32)
                shash = _lottery.db.hashlib.sha256(seed.encode("utf-8")).hexdigest()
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
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
        day = _lottery.bjt_date_key(ts)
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
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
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
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
        pt_today = _lottery.db.pt_date_key(ts) if window_idx <= 0 else _lottery.bjt_date_key(ts)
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
        bid = _lottery.db.canonicalize_bucket_id(bucket_id)
        if _lottery.db.is_retired_ai_studio_model(bid):
            raise ValueError(_lottery.db.MODEL_RETIRED_MESSAGE)
        q = max(1, int(quota))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self.is_pre_blacklisted_locked(conn, did):
                    raise _lottery.PreBlacklistError()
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
                    if old["window_idx"] < 0 or window_idx < 0:
                        continue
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
                    (pt_today, int(window_idx), did, bid, q, "exempt_manual" if window_idx <= 0 else "pending", ts, ts, expires_at),
                )
                issued = cur.fetchone()
                if not issued:
                    raise ValueError("该窗口已发票")
                gid = issued[0]
                if bid in self.exhausted_buckets(conn, ts):
                    self._expire_exhausted_locked(conn, bid, _lottery.db.pt_date_key(ts), ts)
                conn.commit()
                return dict(id=gid, pt_date=pt_today, discord_id=did, bucket_id=bid, granted_quota=q,
                            window_idx=int(window_idx), expires_at=expires_at, is_manual=manual,
                            label_bjt=self._grant_label(window_idx), expire_mode=expire_mode, duration_minutes=minutes or None)
            finally:
                conn.close()

    def submit_or_update_lottery_application(
        self,
        discord_id: str,
        bucket_id: str,
        requested_quota: int,
        *,
        now: float | None = None,
        expected_pt_date: str | None = None,
        expected_window_idx: int | None = None,
    ) -> dict[str, Any]:
        from . import lottery as _lottery

        expected = _expected_window(expected_pt_date, expected_window_idx)
        ts = _lottery.db.time.time() if now is None else float(now)
        # A guarded write targets an existing window. A separate tick could
        # commit settlements even if the transaction below rejects the request.
        if expected is None:
            self.tick_lottery_and_audits(now=ts)
        if not self.is_lottery_mode_enabled():
            raise ValueError("当前站点未开启分时抽签模式。")
        if self.is_maintenance_closed() and not self.is_admin_discord(discord_id):
            raise ValueError(self.get_maintenance_message())

        did = str(discord_id).strip()
        bid = _lottery.db.canonicalize_bucket_id(bucket_id)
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
                if now is None:
                    ts = _lottery.db.time.time()
                w_row = self._open_window_locked(conn, ts)
                _check_expected_window(w_row, expected)
                if self.is_pre_blacklisted_locked(conn, did):
                    raise _lottery.PreBlacklistError()
                urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if urow is None:
                    raise ValueError("用户不存在，请重新登录。")
                user = self._row_to_discord_user(urow, now=ts)
                if user["is_banned"] or user["guild_status"] != "active":
                    raise ValueError("你的账号当前处于受限状态，无法参与申领。")
                if not user["activation_active"]:
                    raise ValueError("你的门户饭票周期已到期，请重新登录后再报名。")
                if user["application_frozen"] or user["penalty_stacks"] >= _lottery.db.FREEZE_PENALTY_STACKS:
                    reason = user["freeze_reason"] or f"累计违规惩罚已达 {user['penalty_stacks']} 层"
                    raise ValueError(f"你的申请窗口权限已被冻结（{reason}），请通过门户下方申诉渠道提交申诉。")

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

                w_preview = _lottery.db.compute_applicant_weight(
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

    def cancel_lottery_application(
        self,
        discord_id: str,
        *,
        now: float | None = None,
        expected_pt_date: str | None = None,
        expected_window_idx: int | None = None,
    ) -> dict[str, Any]:
        from . import lottery as _lottery

        expected = _expected_window(expected_pt_date, expected_window_idx)
        ts = _lottery.db.time.time() if now is None else float(now)
        if expected is None:
            self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if now is None:
                    ts = _lottery.db.time.time()
                w_row = self._open_window_locked(conn, ts)
                _check_expected_window(w_row, expected)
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
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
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
                audit = ("exempt_manual" if int(g_row["window_idx"] or 0) <= 0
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
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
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
                frozen = bool(urow["application_frozen"] or stacks >= _lottery.db.FREEZE_PENALTY_STACKS)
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
                    (_lottery.db.uuid.uuid4().hex, did, stacks, 1 if frozen else 0, reason, _lottery.db._json_dumps(snap), ts,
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
        from . import lottery as _lottery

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
                        "avatar_url": f"/__zy/admin/avatar/{r['avatar']}" if r["avatar"] and _lottery._AVATAR.fullmatch(r["avatar"]) else "",
                        "appeal_type": r["appeal_type"],
                        "ban_reason_snapshot": r["ban_reason_snapshot"],
                        "stacks_at_submit": int(r["stacks_at_submit"]),
                        "frozen_at_submit": bool(r["frozen_at_submit"]),
                        "current_stacks": int(r["current_stacks"] or 0),
                        "current_frozen": bool(r["current_frozen"] or int(r["current_stacks"] or 0) >= _lottery.db.FREEZE_PENALTY_STACKS),
                        "user_reason": r["user_reason"],
                        "events_snapshot": _lottery.db._json_loads(r["events_snapshot_json"], []),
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
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
        pt_today = _lottery.db.pt_date_key(ts)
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
