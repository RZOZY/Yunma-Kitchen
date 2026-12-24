from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from .. import db
from .models import AccessDecision, QuotaReservation


class QuotaMixin:
    def reset_daily_usage(self, subject_id: str, bucket_id: str | None = None, *, pt_date: str | None = None) -> int:
        day = pt_date or db.pt_date_key()
        with self._lock:
            conn = self._connect()
            try:
                if bucket_id:
                    cur = conn.execute(
                        "DELETE FROM daily_usage WHERE subject_id=? AND pt_date=? AND bucket_id=?",
                        (subject_id, day, bucket_id),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM daily_usage WHERE subject_id=? AND pt_date=?",
                        (subject_id, day),
                    )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    # ------------------------------------------------------------------ Policy & Concurrency-Safe Quota Engine

    def _subject_id_for_key(self, key_row: dict[str, Any]) -> str:
        if key_row.get("owner_type") == "discord" and key_row.get("discord_id"):
            return f"discord:{key_row['discord_id']}"
        return "key:" + str(key_row["key_id"] if self.peer.enabled else key_row["id"])

    def resolve_effective_policy(self, key_row: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        """Only today's grant contributes quota. Tier metadata is for legacy displays."""
        ts = db.time.time() if now is None else float(now)
        did = str(key_row.get("discord_id") or "")
        user = self.get_discord_user(did) or {}
        bound = bool(user and key_row.get("owner_type") == "discord")
        admin = bound and self.is_admin_discord(did)
        buckets = self.list_buckets()
        default = db.UNLIMITED if admin else 0
        limits = {b["id"]: default for b in buckets}
        grant = None
        if user and not admin:
            with db.closing(self._connect()) as conn:
                grant = conn.execute(f"""SELECT * FROM quota_grants WHERE discord_id=? AND {self._ACTIVE_GRANT}
                    ORDER BY id DESC LIMIT 1""", (did, db.pt_date_key(ts), ts)).fetchone()
        total = default
        if grant:
            total = grant["granted_quota"] - grant["returned_quota"]
            limits[grant["bucket_id"]] = total
        rpm = key_row.get("rpm_override")
        if rpm is None:
            rpm = user.get("custom_rpm_limit")
        until = float(user.get("activated_until") or 0)
        return {
            "subject_id": self._subject_id_for_key(key_row),
            "is_admin": admin,
            "bound": bound,
            "has_claim": grant is not None,
            "tier_id": user.get("tier_id", "default"),
            "tier_name": "管理员" if admin else "社区成员",
            "is_banned": user.get("is_banned", False),
            "ban_reason": user.get("ban_reason", ""),
            "guild_status": user.get("guild_status", "active"),
            "lease_required": not admin,
            "lease_active": admin or until > ts,
            "activated_until": until,
            "cycle_days": self.get_activation_cycle_days(),
            "daily_total_limit": total,
            "bucket_limits": limits,
            "fallback_bucket_limit": default,
            "rpm_limit": db.UNLIMITED if admin else int(10 if rpm is None else rpm),
            "allowed_models": [] if admin else list(key_row.get("allowed_models") or []),
            "allowed_account_tiers": [] if admin else list(key_row.get("allowed_account_tiers") or []),
            "save_payload": self.get_setting("global_save_payload", "0") == "1" and bool(key_row.get("save_payload")),
            "buckets": buckets,
        }

    def check_non_gen_key_access(
        self,
        key_row: dict[str, Any],
        *,
        client_ua: str | None = None,
        client_ip: str = "",
        now: float | None = None,
    ) -> tuple[bool, int, str, str, dict[str, Any]]:
        """Validate key status, ban, guild membership, activation lease, and UA for non-generation endpoints (e.g. /v1/models)."""
        ts = db.time.time() if now is None else float(now)
        policy = self.resolve_effective_policy(key_row, now=ts)
        if not policy["bound"]:
            return False, 401, "authentication_error", "密钥未绑定有效的 Discord 账号。", policy
        if policy["is_banned"]:
            return False, 403, "account_banned", "账号已封禁，请前往门户查看申诉信息。", policy
        if not policy["is_admin"]:
            if policy["guild_status"] != "active" or not policy["lease_active"]:
                reason = "guild_revoked" if policy["guild_status"] != "active" else "lease_expired"
                self.kick_delete(key_row["discord_id"], reason=reason, now=ts)
                return False, 401, reason, "社区资格或七天租约已失效，请重新登录 Discord。", policy
            if self.is_maintenance_closed():
                return False, 503, "site_maintenance", self.get_maintenance_message(), policy
        if not key_row.get("enabled", True):
            return False, 403, "key_disabled", "该 API 密钥已被停用。", policy
        if key_row.get("expires_at") is not None and ts >= float(key_row["expires_at"]):
            return False, 403, "key_expired", "该 API 密钥已过期。", policy
        if policy["is_admin"]:
            return True, 200, "", "", policy
        if not policy["has_claim"]:
            return False, 403, "no_active_claim", "今日尚无有效饭票，请前往门户申请抽签。", policy
        if client_ua is not None and not policy["is_admin"]:
            risk = self.evaluate_and_record_coding_risk(key_row, client_ua=client_ua, client_ip=client_ip, now=ts)
            if risk["blocked"]:
                policy["ua_flagged"] = True
                return False, 403, risk["reason_code"], risk["message"], policy
        return True, 200, "", "", policy

    def acquire_quota_slot(
        self,
        api_key: str,
        model: str,
        *,
        now: float | None = None,
        check_rpm: bool = True,
        client_ua: str | None = None,
        client_ip: str = "",
        request_body: bytes = b"",
        protocol: str = "openai",
    ) -> AccessDecision:
        """Validate Key, permissions, guild status, lease, UA, lottery grant, anti-junk, RPM, and reserve 1 slot."""
        ts = db.time.time() if now is None else float(now)
        norm_ua_for_log = db.normalize_ua(client_ua) if client_ua is not None else ""
        key_row = self.get_key_by_value(api_key)
        if key_row is None:
            reason, message = self.invalid_key_error(api_key)
            return db.AccessDecision(False, 401, reason, message)
        if db.is_retired_ai_studio_model(model):
            return db.AccessDecision(False, 400, "model_retired", db.MODEL_RETIRED_MESSAGE, key_row=key_row)
        ok, code, error, message, policy = self.check_non_gen_key_access(key_row, now=ts)
        if not ok and error != "no_active_claim":
            return db.AccessDecision(False, code, error, message, key_row=key_row, policy=policy)
        self.tick_lottery_and_audits(now=ts)
        if not ok:
            policy = self.resolve_effective_policy(key_row, now=ts)
            if not policy["has_claim"]:
                return db.AccessDecision(False, code, error, message, key_row=key_row, policy=policy)

        ua_flagged = False
        if not policy["is_admin"] and (client_ua is not None or request_body):
            risk = self.evaluate_and_record_coding_risk(
                key_row, client_ua=client_ua, client_ip=client_ip,
                request_body=request_body, protocol=protocol, now=ts)
            if risk["blocked"]:
                return db.AccessDecision(
                    allowed=False,
                    status_code=403,
                    error_type=risk["reason_code"],
                    message=risk["message"],
                    ua_flagged=True,
                    key_row=key_row,
                    policy=policy,
                )

        buckets = policy["buckets"]
        model = model.strip()
        bucket_id = db.resolve_bucket(model, buckets)
        if bucket_id == "other" and db.is_google_family_model(model):
            return db.AccessDecision(
                allowed=False, status_code=400, error_type="model_retired",
                message=db.MODEL_RETIRED_MESSAGE, key_row=key_row, policy=policy,
            )
        if not db.is_model_allowed(model, policy["allowed_models"], buckets):
            return db.AccessDecision(
                allowed=False,
                status_code=403,
                error_type="model_not_allowed",
                message=f"当前密钥无权调用模型「{model}」。",
                key_row=key_row,
                policy=policy,
            )

        subject_id = policy["subject_id"]

        # Keep the carbon check atomic with reservation, including across PT midnight.
        carbon = bucket_id == "pg-gemini-4-carbon"
        with self._lock if carbon else nullcontext():
            if carbon and sum(
                v for (sid, _, bid), v in self._inflight.items()
                if sid == subject_id and bid == bucket_id
            ) >= 1:
                return db.AccessDecision(
                    allowed=False, status_code=429, error_type="user_carbon_inflight",
                    retry_after=15, bucket_id=bucket_id, key_row=key_row, policy=policy,
                    message="您上一条 4C (pg-gemini-4-carbon) 请求仍在深思生成中，请等待完成或停止后再发（本次不扣饭票）。",
                )

            if check_rpm and not policy["is_admin"]:
                rpm_ok, _rem, retry_after = self.rpm_limiter.check_and_hit(
                    subject_id, policy["rpm_limit"], now=ts
                )
                if not rpm_ok:
                    return db.AccessDecision(
                        allowed=False,
                        status_code=429,
                        error_type="rpm_limit_exceeded",
                        message=f"请求过于频繁（上限 {policy['rpm_limit']} 次/分钟），请 {retry_after} 秒后重试。",
                        retry_after=retry_after,
                        bucket_id=bucket_id,
                        key_row=key_row,
                        policy=policy,
                    )

            pt_day = db.pt_date_key(ts)
            if bucket_id == "other":
                # A direct ticket for one external upstream cannot authorize a different one.
                bucket_id = model
            reserved_grant_id: int | None = None

            if not policy["is_admin"]:
                did = str(key_row["discord_id"])
                junk_res = (
                    db.inspect_request_for_junk(
                        request_body,
                        protocol=protocol,
                        subject_id=subject_id,
                        now=ts,
                    )
                    if request_body
                    else None
                )
                b_disp_map = {b["id"]: b["display_name"] for b in buckets}
                with self._lock:
                    conn = self._connect()
                    try:
                        g_row = conn.execute(
                            f"""
                            SELECT * FROM quota_grants
                            WHERE discord_id=? AND {self._ACTIVE_GRANT}
                            ORDER BY id DESC LIMIT 1
                            """,
                            (did, pt_day, ts),
                        ).fetchone()
                        if g_row is None:
                            w_sched = self.get_setting("lottery_window_times_bjt", db.DEFAULT_WINDOW_TIMES_BJT)
                            return db.AccessDecision(
                                allowed=False,
                                status_code=403,
                                error_type="no_active_claim",
                                message=f"当前尚未持有今日中签模型额度，请在开锅窗口期（北京时间 {w_sched}）前往门户申请抽签。",
                                bucket_id=bucket_id,
                                key_row=key_row,
                                policy=policy,
                            )
                        gid = int(g_row["id"])
                        g_bid = str(g_row["bucket_id"])
                        eff_limit = max(0, int(g_row["granted_quota"]) - int(g_row["returned_quota"]))
                        used_v = int(g_row["used_valid"])
                        inflight_g = self._inflight_grants.get(gid, 0)
                        rem_g = max(0, eff_limit - used_v - inflight_g)

                        if g_bid != bucket_id:
                            g_name = b_disp_map.get(g_bid, g_bid)
                            return db.AccessDecision(
                                allowed=False,
                                status_code=403,
                                error_type="model_not_claimed",
                                message=f"你当前中签持有的模型系列为「{g_name}」（剩余 {rem_g} 次），无法调用「{model}」，请在酒馆切换为已中签模型。",
                                bucket_id=bucket_id,
                                used=used_v,
                                limit=eff_limit,
                                key_row=key_row,
                                policy=policy,
                            )

                        if junk_res is not None and junk_res.is_junk_strike:
                            strikes = int(g_row["junk_strikes"] or 0) + 1
                            self.peer.bump(conn, "quota_grant", gid, ts, a=0, b=1)
                            if strikes >= db.JUNK_STRIKE_LIMIT:
                                conn.execute(
                                    "UPDATE quota_grants SET junk_strikes=?, status='revoked_junk', audit_status='already_penalized_junk', updated_at=? WHERE id=?",
                                    (strikes, ts, gid),
                                )
                                new_stacks = self._apply_penalty_delta_locked(
                                    conn,
                                    discord_id=did,
                                    pt_date=pt_day,
                                    reason_code="junk_abuse",
                                    delta_stacks=2,
                                    snapshot=f"{pt_day} 持「{g_bid}」饭票期间连续 {strikes} 次触发无意义刷次数特征（{junk_res.reason}），当场作废剩余额度并叠加 2 层 DEBUFF",
                                    ts=ts,
                                )
                                conn.commit()
                                return db.AccessDecision(
                                    allowed=False,
                                    status_code=403,
                                    error_type="junk_abuse_blocked",
                                    message=f"检测到连续发送无意义文本或异常参数恶意消耗额度（{junk_res.reason}），当前饭票已作废并叠加 2 层惩罚 DEBUFF（当前 {new_stacks} 层）。如有异议请前往门户提交申诉。",
                                    bucket_id=bucket_id,
                                    used=used_v,
                                    limit=eff_limit,
                                    key_row=key_row,
                                    policy=policy,
                                )
                            else:
                                conn.execute(
                                    "UPDATE quota_grants SET junk_strikes=?, updated_at=? WHERE id=?",
                                    (strikes, ts, gid),
                                )
                                conn.commit()

                        if used_v + inflight_g >= eff_limit:
                            if inflight_g == 0 and used_v >= eff_limit:
                                conn.execute(
                                    "UPDATE quota_grants SET status='exhausted', updated_at=? WHERE id=?",
                                    (ts, gid),
                                )
                                conn.commit()
                            sec_left = db.seconds_until_pt_midnight(ts)
                            return db.AccessDecision(
                                allowed=False,
                                status_code=429,
                                error_type="grant_quota_exhausted",
                                message=f"本轮中签的「{b_disp_map.get(g_bid, g_bid)}」额度已全部用完（{used_v} / {eff_limit}），可在下一锅开窗时前往门户重新申请。",
                                retry_after=sec_left,
                                bucket_id=bucket_id,
                                used=used_v,
                                limit=eff_limit,
                                key_row=key_row,
                                policy=policy,
                            )

                        self._inflight_grants[gid] = inflight_g + 1
                        self._inflight[(subject_id, pt_day, bucket_id)] = (
                            self._inflight.get((subject_id, pt_day, bucket_id), 0) + 1
                        )
                        self._inflight_total[(subject_id, pt_day)] = (
                            self._inflight_total.get((subject_id, pt_day), 0) + 1
                        )
                        self._inflight_lifetime[key_row["id"]] = (
                            self._inflight_lifetime.get(key_row["id"], 0) + 1
                        )
                        reserved_grant_id = gid
                        used_bucket = used_v
                        bucket_limit = eff_limit
                    finally:
                        conn.close()
            else:
                used_bucket = 0
                bucket_limit = db.UNLIMITED
                with self._lock:
                    k = (subject_id, pt_day, bucket_id)
                    self._inflight[k] = self._inflight.get(k, 0) + 1
                    self._inflight_total[k[:2]] = self._inflight_total.get(k[:2], 0) + 1
                    self._inflight_lifetime[key_row["id"]] = self._inflight_lifetime.get(key_row["id"], 0) + 1

        reservation = db.QuotaReservation(
            subject_id=subject_id,
            pt_date=pt_day,
            bucket_id=bucket_id,
            key_row_id=key_row["id"],
            key_id=key_row["key_id"],
            key_name=key_row["name"],
            discord_id=key_row.get("discord_id"),
            save_payload=policy["save_payload"],
            allow_web_search=bool(key_row.get("allow_web_search", True)),
            allowed_account_tiers=list(policy["allowed_account_tiers"]),
            model=model,
            used_before=used_bucket,
            limit=bucket_limit,
            grant_id=reserved_grant_id,
            client_ua=norm_ua_for_log,
            client_ip=(client_ip or "")[:64],
            ua_flagged=ua_flagged,
        )
        return db.AccessDecision(
            allowed=True,
            status_code=200,
            bucket_id=bucket_id,
            used=used_bucket,
            limit=bucket_limit,
            ua_flagged=ua_flagged,
            key_row=key_row,
            policy=policy,
            reservation=reservation,
        )

    def _decrement_inflight_locked(self, res: QuotaReservation) -> None:
        k1 = (res.subject_id, res.pt_date, res.bucket_id)
        v1 = self._inflight.get(k1, 0) - 1
        if v1 > 0:
            self._inflight[k1] = v1
        else:
            self._inflight.pop(k1, None)

        k2 = (res.subject_id, res.pt_date)
        v2 = self._inflight_total.get(k2, 0) - 1
        if v2 > 0:
            self._inflight_total[k2] = v2
        else:
            self._inflight_total.pop(k2, None)

        v3 = self._inflight_lifetime.get(res.key_row_id, 0) - 1
        if v3 > 0:
            self._inflight_lifetime[res.key_row_id] = v3
        else:
            self._inflight_lifetime.pop(res.key_row_id, None)

        if res.grant_id is not None:
            vg = self._inflight_grants.get(res.grant_id, 0) - 1
            if vg > 0:
                self._inflight_grants[res.grant_id] = vg
            else:
                self._inflight_grants.pop(res.grant_id, None)

    def commit_quota_slot(self, res: QuotaReservation | None) -> None:
        """Commit 1 successful call to SQLite and release the in-flight reservation."""
        if res is None:
            return
        now = db.time.time()
        with self._lock:
            if res.committed or res.released:
                return
            conn = None
            try:
                conn = self._connect()
                for bid in (res.bucket_id, "__total__"):
                    conn.execute(
                        """
                        INSERT INTO daily_usage (subject_id, pt_date, bucket_id, success_count, error_count, updated_at)
                        VALUES (?, ?, ?, 1, 0, ?)
                        ON CONFLICT(subject_id, pt_date, bucket_id)
                        DO UPDATE SET success_count = success_count + 1, updated_at = excluded.updated_at
                        """,
                        (res.subject_id, res.pt_date, bid, now),
                    )
                    self.peer.bump(conn, "daily_usage", f"{res.subject_id}|{res.pt_date}|{bid}", now)
                conn.execute(
                    "UPDATE api_keys SET total_used=total_used+1, updated_at=COALESCE(?,updated_at) WHERE id=?",
                    (None if self.peer.enabled else now, res.key_row_id),
                )
                if self.peer.enabled:
                    key = conn.execute("SELECT key_id FROM api_keys WHERE id=?", (res.key_row_id,)).fetchone()
                    if key:
                        self.peer.bump(conn, "api_key_used", key[0], now)
                if res.grant_id is not None:
                    updated = conn.execute(
                        """
                        UPDATE quota_grants
                        SET used_valid = used_valid + 1,
                            returned_quota = CASE WHEN (status IN ('released','returned') OR status GLOB 'revoked_*') THEN MAX(0,returned_quota-1) ELSE returned_quota END,
                            returned_eligible = CASE WHEN (status IN ('released','returned') OR status GLOB 'revoked_*') THEN MAX(0,returned_eligible-1) ELSE returned_eligible END,
                            status = CASE
                                WHEN status = 'active' AND (used_valid + 1) >= (granted_quota - returned_quota)
                                THEN 'exhausted'
                                ELSE status
                            END,
                            updated_at = ?
                        WHERE id = ? AND (? OR (status IN ('released','returned') OR status GLOB 'revoked_*') OR used_valid < granted_quota - returned_quota)
                        """,
                        # A peer may have charged a call since this successful request was reserved.
                        (now, res.grant_id, self.peer.enabled),
                    )
                    if updated.rowcount != 1:
                        raise RuntimeError("Grant no longer has available quota")
                    self.peer.bump(conn, "quota_grant", res.grant_id, now)
                conn.commit()
                res.committed = True
            finally:
                res.released = not res.committed
                self._decrement_inflight_locked(res)
                if conn is not None:
                    conn.close()

    def release_quota_slot(self, res: QuotaReservation | None, *, record_error: bool = False) -> None:
        """Release an in-flight reservation without deducting quota (used on failure/cancel)."""
        if res is None:
            return
        now = db.time.time()
        with self._lock:
            if res.committed or res.released:
                return
            res.released = True
            self._decrement_inflight_locked(res)
            if record_error:
                conn = self._connect()
                try:
                    conn.execute(
                        """
                        INSERT INTO daily_usage (subject_id, pt_date, bucket_id, success_count, error_count, updated_at)
                        VALUES (?, ?, ?, 0, 1, ?)
                        ON CONFLICT(subject_id, pt_date, bucket_id)
                        DO UPDATE SET error_count = error_count + 1, updated_at = excluded.updated_at
                        """,
                        (res.subject_id, res.pt_date, res.bucket_id, now),
                    )
                    self.peer.bump(conn, "daily_usage", f"{res.subject_id}|{res.pt_date}|{res.bucket_id}", now, a=0, b=1)
                    conn.commit()
                finally:
                    conn.close()

    # ------------------------------------------------------------------ Quota Snapshot (for Portal /my & Admin)

    def get_quota_snapshot_for_key(self, key_row: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        pt_day = db.pt_date_key(ts)
        policy = self.resolve_effective_policy(key_row, now=ts)
        subject_id = policy["subject_id"]
        is_discord_lottery = not policy["is_admin"]
        active_grant_row = None
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT bucket_id, success_count, error_count FROM daily_usage WHERE subject_id=? AND pt_date=?",
                    (subject_id, pt_day),
                ).fetchall()
                used_map = {str(r["bucket_id"]): int(r["success_count"]) for r in rows}
                if is_discord_lottery:
                    active_grant_row = conn.execute(
                        f"SELECT * FROM quota_grants WHERE discord_id=? AND {self._ACTIVE_GRANT} ORDER BY id DESC LIMIT 1",
                        (str(key_row["discord_id"]), pt_day, ts),
                    ).fetchone()
            finally:
                conn.close()

        bucket_items = []
        for b in policy["buckets"]:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            if is_discord_lottery:
                if active_grant_row is not None and str(active_grant_row["bucket_id"]) == bid:
                    lim = max(0, int(active_grant_row["granted_quota"]) - int(active_grant_row["returned_quota"]))
                    used = int(active_grant_row["used_valid"])
                else:
                    lim = 0
                    used = used_map.get(bid, 0)
            else:
                lim = int(policy["bucket_limits"].get(bid, policy["fallback_bucket_limit"]))
                used = used_map.get(bid, 0)
            bucket_items.append(
                {
                    "id": bid,
                    "display_name": b["display_name"],
                    "limit": lim,
                    "used": used,
                    "remaining": db.UNLIMITED if lim == db.UNLIMITED else max(0, lim - used),
                    "claimed": bool(active_grant_row is not None and str(active_grant_row["bucket_id"]) == bid) if is_discord_lottery else True,
                }
            )
        total_used_today = used_map.get("__total__", sum(x["used"] for x in bucket_items))
        total_limit_today = int(policy["daily_total_limit"])
        return {
            "pt_date": pt_day,
            "next_reset_ts": db.next_pt_midnight_ts(ts),
            "seconds_until_reset": db.seconds_until_pt_midnight(ts),
            "tier_id": policy["tier_id"],
            "tier_name": policy["tier_name"],
            "rpm_limit": policy["rpm_limit"],
            "daily_total_limit": total_limit_today,
            "daily_total_used": total_used_today,
            "daily_total_remaining": (
                db.UNLIMITED
                if total_limit_today == db.UNLIMITED
                else max(0, total_limit_today - (active_grant_row["used_valid"] if active_grant_row else 0))
            ),
            "buckets": bucket_items,
            "lifetime_total_limit": db.UNLIMITED,
            "lifetime_total_used": int(key_row.get("total_used", 0)),
            "expires_at": key_row.get("expires_at"),
            "status": self._compute_key_status_label(key_row, now=ts),
            "save_payload": policy["save_payload"],
        }
