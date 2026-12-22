from __future__ import annotations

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
        """Resolve effective policy: Tier defaults -> Discord user overrides -> Key overrides."""
        ts = db.time.time() if now is None else float(now)
        buckets = self.list_buckets()
        default_bucket_map = {b["id"]: int(b["default_daily_limit"]) for b in buckets if b.get("enabled", True)}

        is_discord_key = key_row.get("owner_type") == "discord" and bool(key_row.get("discord_id"))
        discord_user: dict[str, Any] | None = None
        if key_row.get("discord_id"):
            discord_user = self.get_discord_user(str(key_row["discord_id"]))
        tier_id = (discord_user or {}).get("tier_id") or "default"
        tier = self.get_tier(tier_id)

        bucket_limits: dict[str, int] = dict(default_bucket_map)
        for bid, val in (tier.get("bucket_limits") or {}).items():
            bucket_limits[str(bid)] = int(val)
        daily_total_limit = int(tier.get("daily_total_limit", db.UNLIMITED))
        fallback_bucket_limit = int(tier.get("fallback_bucket_limit", 25))
        rpm_limit = int(tier.get("rpm_limit", 10))
        allowed_models = list(tier.get("allowed_models") or [])
        allowed_account_tiers = list(tier.get("allowed_account_tiers") or [])

        if discord_user is not None:
            if discord_user.get("custom_total_limit") is not None:
                daily_total_limit = int(discord_user["custom_total_limit"])
            if isinstance(discord_user.get("custom_bucket_limits"), dict):
                for bid, val in discord_user["custom_bucket_limits"].items():
                    bucket_limits[str(bid)] = int(val)
            if discord_user.get("custom_rpm_limit") is not None:
                rpm_limit = int(discord_user["custom_rpm_limit"])

        if key_row.get("daily_total_override") is not None:
            daily_total_limit = int(key_row["daily_total_override"])
        if isinstance(key_row.get("bucket_limits_override"), dict):
            for bid, val in key_row["bucket_limits_override"].items():
                bucket_limits[db.canonicalize_bucket_id(str(bid))] = int(val)
        if key_row.get("rpm_override") is not None:
            rpm_limit = int(key_row["rpm_override"])
        if key_row.get("allowed_models"):
            allowed_models = list(key_row["allowed_models"])
        if key_row.get("allowed_account_tiers"):
            allowed_account_tiers = list(key_row["allowed_account_tiers"])

        global_save = self.get_setting("global_save_payload", "0") == "1"
        save_payload = bool(global_save and key_row.get("save_payload", False))

        cycle_days = self.get_activation_cycle_days()
        # Manual keys are exempt from Discord guild revocation and periodic portal activation lease
        guild_status = str((discord_user or {}).get("guild_status") or "active") if is_discord_key else "active"
        revoke_reason = str((discord_user or {}).get("revoke_reason") or "") if is_discord_key else ""
        lease_required = bool(is_discord_key and cycle_days > 0)
        act_until = float((discord_user or {}).get("activated_until") or 0.0)
        lease_active = True if not lease_required else (act_until > ts)

        return {
            "subject_id": self._subject_id_for_key(key_row),
            "tier_id": tier_id,
            "tier_name": tier.get("name", tier_id),
            "is_banned": bool((discord_user or {}).get("is_banned", False)),
            "ban_reason": (discord_user or {}).get("ban_reason", ""),
            "guild_status": guild_status,
            "revoke_reason": revoke_reason,
            "lease_required": lease_required,
            "lease_active": lease_active,
            "activated_until": act_until,
            "cycle_days": cycle_days,
            "daily_total_limit": daily_total_limit,
            "bucket_limits": bucket_limits,
            "fallback_bucket_limit": fallback_bucket_limit,
            "rpm_limit": rpm_limit,
            "allowed_models": allowed_models,
            "allowed_account_tiers": allowed_account_tiers,
            "save_payload": save_payload,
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
        if key_row.get("owner_type") == "discord" and self.is_maintenance_closed():
            return False, 503, "site_maintenance", self.get_maintenance_message(), {}
        if not key_row.get("enabled", True):
            return False, 403, "key_disabled", "该 API 密钥已被停用。", {}
        if key_row.get("expires_at") is not None and ts >= float(key_row["expires_at"]):
            return False, 403, "key_expired", "该 API 密钥已过期。", {}
        policy = self.resolve_effective_policy(key_row, now=ts)
        if policy.get("is_banned"):
            reason = f"（{policy['ban_reason']}）" if policy.get("ban_reason") else ""
            return False, 403, "account_banned", f"你的社区账号已被限制使用公益站{reason}。", policy
        if policy.get("guild_status") != "active":
            reason = f"（{policy['revoke_reason']}）" if policy.get("revoke_reason") else ""
            return (
                False,
                403,
                "guild_revoked",
                f"你的社区成员或验证身份组状态已失效{reason}，请回门户重新通过 Discord 登录核验。",
                policy,
            )
        if not policy.get("lease_active", True):
            return (
                False,
                403,
                "activation_expired",
                f"你的小锅饭饭票已满 {policy['cycle_days']} 天未续期，请回公益门户登录一键续期（API Key 无需更换）。",
                policy,
            )
        if client_ua is not None:
            ua_v = self.check_and_record_client_ua(key_row, client_ua, client_ip=client_ip, now=ts)
            if not ua_v.allowed:
                return (
                    False,
                    403,
                    "client_ua_blocked",
                    "当前客户端被防贩子/防脚本安全策略拦截，请使用 SillyTavern 酒馆客户端直连调用，禁止接入二次转发聚合器或批跑脚本。",
                    policy,
                )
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
        self.tick_lottery_and_audits(now=ts)
        norm_ua_for_log = db.normalize_ua(client_ua) if client_ua is not None else ""
        key_row = self.get_key_by_value(api_key)
        if key_row is None:
            return db.AccessDecision(
                allowed=False,
                status_code=401,
                error_type="authentication_error",
                message="无效的 API 密钥，请先前往公益门户通过 Discord 登录领取。",
            )
        if not key_row.get("enabled", True):
            return db.AccessDecision(
                allowed=False,
                status_code=403,
                error_type="key_disabled",
                message="该 API 密钥已被管理员停用。",
                key_row=key_row,
            )
        if key_row.get("expires_at") is not None and ts >= float(key_row["expires_at"]):
            return db.AccessDecision(
                allowed=False,
                status_code=403,
                error_type="key_expired",
                message="该 API 密钥已过期。",
                key_row=key_row,
            )
        if key_row.get("owner_type") == "discord" and self.is_maintenance_closed():
            return db.AccessDecision(
                allowed=False,
                status_code=503,
                error_type="site_maintenance",
                message=self.get_maintenance_message(),
                key_row=key_row,
            )

        policy = self.resolve_effective_policy(key_row, now=ts)
        if policy["is_banned"]:
            reason = f"（{policy['ban_reason']}）" if policy["ban_reason"] else ""
            return db.AccessDecision(
                allowed=False,
                status_code=403,
                error_type="account_banned",
                message=f"你的社区账号已被限制使用公益站{reason}。",
                key_row=key_row,
                policy=policy,
            )
        if policy.get("guild_status") != "active":
            reason = f"（{policy['revoke_reason']}）" if policy.get("revoke_reason") else ""
            return db.AccessDecision(
                allowed=False,
                status_code=403,
                error_type="guild_revoked",
                message=f"你的社区成员或验证身份组状态已失效{reason}，请回门户重新通过 Discord 登录核验。",
                key_row=key_row,
                policy=policy,
            )
        if not policy.get("lease_active", True):
            return db.AccessDecision(
                allowed=False,
                status_code=403,
                error_type="activation_expired",
                message=f"你的小锅饭饭票已满 {policy['cycle_days']} 天未续期，请回公益门户登录点击「一键续期」后继续使用（API Key 无需更换）。",
                key_row=key_row,
                policy=policy,
            )

        ua_flagged = False
        if client_ua is not None:
            ua_v = self.check_and_record_client_ua(key_row, client_ua, client_ip=client_ip, now=ts)
            ua_flagged = ua_v.flagged
            norm_ua_for_log = ua_v.normalized_ua
            if not ua_v.allowed:
                return db.AccessDecision(
                    allowed=False,
                    status_code=403,
                    error_type="client_ua_blocked",
                    message="当前客户端被防贩子/防脚本安全策略拦截，请使用 SillyTavern 酒馆客户端直连调用，禁止接入二次转发聚合器或批跑脚本。",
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

        if check_rpm:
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
        is_external_non_google = (bucket_id == "other" and not db.is_google_family_model(model))
        is_discord_lottery = (
            key_row.get("owner_type") == "discord"
            and bool(key_row.get("discord_id"))
            and self.is_lottery_mode_enabled()
            and not is_external_non_google
        )
        reserved_grant_id: int | None = None

        if is_discord_lottery:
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
                        """
                        SELECT * FROM quota_grants
                        WHERE discord_id=? AND pt_date=? AND status='active'
                        ORDER BY id DESC LIMIT 1
                        """,
                        (did, pt_day),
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
            with self._lock:
                conn = self._connect()
                try:
                    # 1. Lifetime total limit (typically for manual keys)
                    total_limit = int(key_row.get("total_limit", db.UNLIMITED))
                    if total_limit != db.UNLIMITED:
                        fresh_row = conn.execute(
                            "SELECT total_used FROM api_keys WHERE id = ?", (key_row["id"],)
                        ).fetchone()
                        lifetime_used = int(fresh_row["total_used"]) if fresh_row else int(key_row["total_used"])
                        in_flight_life = self._inflight_lifetime.get(key_row["id"], 0)
                        if lifetime_used + in_flight_life >= total_limit:
                            return db.AccessDecision(
                                allowed=False,
                                status_code=429,
                                error_type="total_quota_exceeded",
                                message=f"该密钥总调用次数已用完（{lifetime_used} / {total_limit}）。",
                                bucket_id=bucket_id,
                                used=lifetime_used,
                                limit=total_limit,
                                key_row=key_row,
                                policy=policy,
                            )

                    # 2. Daily total limit (PT day)
                    daily_total_limit = int(policy["daily_total_limit"])
                    if daily_total_limit != db.UNLIMITED:
                        trow = conn.execute(
                            "SELECT success_count FROM daily_usage WHERE subject_id=? AND pt_date=? AND bucket_id='__total__'",
                            (subject_id, pt_day),
                        ).fetchone()
                        used_total = int(trow["success_count"]) if trow else 0
                        inflight_total = self._inflight_total.get((subject_id, pt_day), 0)
                        if used_total + inflight_total >= daily_total_limit:
                            sec_left = db.seconds_until_pt_midnight(ts)
                            return db.AccessDecision(
                                allowed=False,
                                status_code=429,
                                error_type="daily_total_quota_exceeded",
                                message=f"今日总调用次数已用完（{used_total} / {daily_total_limit}），将于北京时间 {db.next_reset_bjt_hm(ts)} 自动刷新。",
                                retry_after=sec_left,
                                bucket_id=bucket_id,
                                used=used_total,
                                limit=daily_total_limit,
                                key_row=key_row,
                                policy=policy,
                            )

                    # 3. Per-model-bucket daily limit (PT day)
                    bucket_limits = policy["bucket_limits"]
                    bucket_limit = int(
                        bucket_limits.get(bucket_id, policy["fallback_bucket_limit"])
                    )
                    brow = conn.execute(
                        "SELECT success_count FROM daily_usage WHERE subject_id=? AND pt_date=? AND bucket_id=?",
                        (subject_id, pt_day, bucket_id),
                    ).fetchone()
                    used_bucket = int(brow["success_count"]) if brow else 0
                    inflight_bucket = self._inflight.get((subject_id, pt_day, bucket_id), 0)
                    if bucket_limit != db.UNLIMITED and (used_bucket + inflight_bucket >= bucket_limit):
                        sec_left = db.seconds_until_pt_midnight(ts)
                        return db.AccessDecision(
                            allowed=False,
                            status_code=429,
                            error_type="bucket_quota_exceeded",
                            message=f"模型档位「{bucket_id}」今日配额已用完（{used_bucket} / {bucket_limit}），将于北京时间 {db.next_reset_bjt_hm(ts)} 自动刷新。",
                            retry_after=sec_left,
                            bucket_id=bucket_id,
                            used=used_bucket,
                            limit=bucket_limit,
                            key_row=key_row,
                            policy=policy,
                        )

                    # Reserve in-flight counters atomically
                    self._inflight[(subject_id, pt_day, bucket_id)] = inflight_bucket + 1
                    self._inflight_total[(subject_id, pt_day)] = (
                        self._inflight_total.get((subject_id, pt_day), 0) + 1
                    )
                    self._inflight_lifetime[key_row["id"]] = (
                        self._inflight_lifetime.get(key_row["id"], 0) + 1
                    )
                finally:
                    conn.close()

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
                            status = CASE
                                WHEN status = 'active' AND (used_valid + 1) >= (granted_quota - returned_quota)
                                THEN 'exhausted'
                                ELSE status
                            END,
                            updated_at = ?
                        WHERE id = ? AND (? OR used_valid < granted_quota - returned_quota)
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
        policy = self.resolve_effective_policy(key_row)
        subject_id = policy["subject_id"]
        is_discord_lottery = (
            key_row.get("owner_type") == "discord"
            and bool(key_row.get("discord_id"))
            and self.is_lottery_mode_enabled()
        )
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
                        "SELECT * FROM quota_grants WHERE discord_id=? AND pt_date=? AND status='active' ORDER BY id DESC LIMIT 1",
                        (str(key_row["discord_id"]), pt_day),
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
                else max(0, total_limit_today - total_used_today)
            ),
            "buckets": bucket_items,
            "lifetime_total_limit": int(key_row.get("total_limit", db.UNLIMITED)),
            "lifetime_total_used": int(key_row.get("total_used", 0)),
            "expires_at": key_row.get("expires_at"),
            "status": self._compute_key_status_label(key_row, now=ts),
            "save_payload": policy["save_payload"],
        }
