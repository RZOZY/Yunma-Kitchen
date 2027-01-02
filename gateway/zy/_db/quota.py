from __future__ import annotations

from typing import Any

from .. import db
from ..token_estimator import CARBON, GOVERNED, pool_prefix, request_budget, ticket_count, worst_total_tokens
from .models import AccessDecision, QuotaReservation
from .standing import PreBlacklistError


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
        grants = []
        if user and not admin:
            with db.closing(self._connect()) as conn:
                grants = self.active_grants(conn, ts, did, include_paused=True)
        total = default
        for grant in grants:
            bid = grant["bucket_id"]
            limit = self.eff_limit(grant)
            total += limit
            limits[bid] = limits.get(bid, 0) + limit
        rpm = key_row.get("rpm_override")
        if rpm is None:
            rpm = user.get("custom_rpm_limit")
        until = float(user.get("activated_until") or 0)
        return {
            "subject_id": self._subject_id_for_key(key_row),
            "is_admin": admin,
            "bound": bound,
            "has_claim": bool(grants),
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
        if not policy["is_admin"] and self.check_and_lock_pre_blacklist(key_row["discord_id"], now=ts):
            return False, 403, PreBlacklistError.reason_code, PreBlacklistError.message, policy
        if policy["is_banned"]:
            return False, 403, "account_banned", "账号已封禁，请前往门户查看申诉信息。", policy
        if not policy["is_admin"]:
            if policy["guild_status"] != "active":
                self.kick_delete(key_row["discord_id"], reason="guild_revoked", now=ts)
                return False, 401, "guild_revoked", "社区资格已失效，请重新登录 Discord。", policy
            if not policy["lease_active"]:
                return False, 401, "lease_expired", "七天租约已到期，请重新登录 Discord 续期。", policy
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

    def check_non_gen_rpm(self, policy, *, now=None):
        return self.rpm_limiter.check_and_hit(f"{policy['subject_id']}:count_tokens", policy["rpm_limit"], now=now)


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
        _origin=None,
        _lease_id=None,
        _budget=None,
        _junk=None,
    ) -> AccessDecision:
        """Authenticate and reserve on the authoritative writer before forwarding."""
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

        est_tokens, output_limit = _budget or request_budget(request_body, protocol)
        reserve_cost = 0 if policy["is_admin"] else 1
        unit = 100000

        carbon = bucket_id == CARBON
        with self._lock, db.closing(self._connect()) as conn:
            if self.peer.is_fenced:
                return AccessDecision(False, 409, "not_primary", "请通过主节点申请租约。")
            conn.execute("BEGIN IMMEDIATE")
            if not policy["is_admin"] and self.is_pre_blacklisted_locked(conn, key_row["discord_id"]):
                return AccessDecision(False, 403, PreBlacklistError.reason_code, PreBlacklistError.message,
                                      key_row=key_row, policy=policy)
            if bucket_id in GOVERNED and not policy["is_admin"]:
                prefix = pool_prefix(bucket_id)
                limits = db.THRESHOLDS
                hard_max = limits[prefix + "_hard_max"]
                if est_tokens > hard_max:
                    return AccessDecision(False, 400, "context_too_large",
                        f"预计输入 {est_tokens} 个 Token，超过单次上限 {hard_max}，请缩短上下文（不扣饭票）。",
                        bucket_id=bucket_id, key_row=key_row, policy=policy)
                unit = limits[prefix + "_ticket_tokens"]
                tokens = worst_total_tokens(est_tokens, output_limit)
                reserve_cost = ticket_count(tokens, unit)
            if carbon and conn.execute("""SELECT 1 FROM quota_grant_leases
                    WHERE subject_id=? AND bucket_id=? AND state='reserved'""", (subject_id, bucket_id)).fetchone():
                return AccessDecision(
                    False,
                    429,
                    "user_carbon_inflight",
                    f"您上一条 4C ({bucket_id}) 请求仍在深思生成中，请等待完成或停止后再发（本次不扣饭票）。",
                    retry_after=15,
                    bucket_id=bucket_id,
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
            reserved_grant_id = None
            g_row = None
            used_bucket, bucket_limit = 0, db.UNLIMITED
            benchmark, est_slots_bound = 0, 1
            if policy["is_admin"]:
                row = conn.execute("SELECT payload FROM matrix_snapshots WHERE bucket_id=?", (bucket_id,)).fetchone()
                tokens = (5 * est_tokens + 3) // 4 + max(output_limit, 131072)
                benchmark, est_slots_bound = self._lease_bound(bucket_id, db._json_loads(row[0], {}) if row else {}, tokens)
            else:
                did = str(key_row["discord_id"])
                junk_res = _junk or (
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
                grants = self.active_grants(conn, ts, did, include_paused=True)
                if not grants:
                    return AccessDecision(False, 403, "no_active_claim", "请前往门户申请抽签。",
                                          bucket_id=bucket_id, key_row=key_row, policy=policy)
                exhausted = self.exhausted_buckets(conn, ts)
                # Each request must fit on one grant. Keep the largest remainder
                # for the error response if none of the matching grants fits.
                rem_g = -1
                for grant in grants:
                    if grant["bucket_id"] != bucket_id:
                        continue
                    inflight = self._get_gen_inflight_cost_locked(
                        conn, grant["id"], self.grant_key(grant), grant["grant_gen"])
                    remaining = max(0, self.eff_limit(grant) - grant["used_valid"] - inflight)
                    if remaining > rem_g:
                        g_row, rem_g, inflight_g = grant, remaining, inflight
                    if remaining >= reserve_cost:
                        break
                if g_row is None:
                    names = "、".join(b_disp_map.get(g["bucket_id"], g["bucket_id"]) for g in grants
                                     if g["bucket_id"] not in exhausted)
                    return AccessDecision(False, 403, "model_not_claimed",
                        f"当前可用模型为「{names or '暂无'}」，无法调用「{model}」。",
                        bucket_id=bucket_id, key_row=key_row, policy=policy)
                if bucket_id in exhausted:
                    return AccessDecision(False, 429, "upstream_daily_exhausted",
                        "今日物理额度已耗尽，跨日饭票余额已保留。", retry_after=db.seconds_until_pt_midnight(ts),
                        bucket_id=bucket_id, key_row=key_row, policy=policy)
                gid = reserved_grant_id = g_row["id"]
                g_bid = g_row["bucket_id"]
                eff_limit = bucket_limit = self.eff_limit(g_row)
                used_v = used_bucket = g_row["used_valid"]
                if 0 < rem_g < reserve_cost:
                    return AccessDecision(False, 429, "insufficient_grant_for_large_context",
                        f"本次请求预计最多需要 {reserve_cost} 张饭票，当前剩余 {rem_g} 张，每票 {unit} Token。"
                        "请缩短上下文或等待更多饭票。",
                        bucket_id=bucket_id, used=used_v, limit=eff_limit, key_row=key_row, policy=policy)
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
                if bucket_id in GOVERNED:
                    # Existing grants can spend their own idle slots even when no new grants fit.
                    supply = self._physical_supply(conn, bucket_id, ts)
                    benchmark, est_slots_bound = self._lease_bound(bucket_id, supply.snapshot, tokens)
                    reason = supply.block_reason
                    if not reason and max(reserve_cost, est_slots_bound) > supply.remaining_slots:
                        reason = "insufficient_headroom"
                    if reason:
                        unavailable = reason == "snapshot_unavailable"
                        return AccessDecision(False, 503 if unavailable else 429, reason,
                            "上游容量快照暂不可用，请稍后重试。" if unavailable else "上游剩余物理额度不足，请稍后重试（不扣饭票）。",
                            retry_after=5, bucket_id=bucket_id, key_row=key_row, policy=policy)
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
            reservation = QuotaReservation(
                ticket_cost=reserve_cost, reserve_cost=reserve_cost, unit_tokens=unit,
                est_input_tokens=est_tokens, grant_gen=g_row["grant_gen"] if g_row else 1,
                lease_id=_lease_id or db.uuid.uuid4().hex, write_epoch=self.peer.current_write_epoch,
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
            self._reserve_locked(conn, reservation, ts, g_row, _origin, benchmark, est_slots_bound)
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
            key = (res.grant_id, res.grant_gen)
            self._inflight_grants_by_gen[key] -= res.reserve_cost
            if self._inflight_grants_by_gen[key] <= 0:
                self._inflight_grants_by_gen.pop(key, None)

    def commit_quota_slot(self, res: QuotaReservation | None, *, total_tokens=0) -> None:
        if res is not None and not (res.committed or res.released):
            result = self.settle_lease(res.lease_id, "committed", forwarded=res.forwarded_to_upstream,
                                       total_tokens=total_tokens)
            res.apply_settlement(result)

    def release_quota_slot(self, res: QuotaReservation | None, *, record_error=False, total_tokens=0) -> None:
        if res is not None and not (res.committed or res.released):
            result = self.settle_lease(res.lease_id, "released", forwarded=res.forwarded_to_upstream,
                                       total_tokens=total_tokens, record_error=record_error)
            res.apply_settlement(result)

    # ------------------------------------------------------------------ Quota Snapshot (for Portal /my & Admin)

    def get_quota_snapshot_for_key(self, key_row: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        pt_day = db.pt_date_key(ts)
        policy = self.resolve_effective_policy(key_row, now=ts)
        subject_id = policy["subject_id"]
        is_discord_lottery = not policy["is_admin"]
        grants = {}
        paused = set()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT bucket_id, success_count, error_count FROM daily_usage WHERE subject_id=? AND pt_date=?",
                    (subject_id, pt_day),
                ).fetchall()
                used_map = {str(r["bucket_id"]): int(r["success_count"]) for r in rows}
                if is_discord_lottery:
                    paused = self.exhausted_buckets(conn, ts)
                    for grant in self.active_grants(conn, ts, str(key_row["discord_id"]), include_paused=True):
                        grants.setdefault(grant["bucket_id"], []).append(grant)
            finally:
                conn.close()

        bucket_items = []
        for b in policy["buckets"]:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            rows = grants.get(bid, [])
            if is_discord_lottery:
                lim = sum(self.eff_limit(g) for g in rows)
                used = sum(g["used_valid"] for g in rows) if rows else used_map.get(bid, 0)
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
                    "claimed": bool(rows) if is_discord_lottery else True,
                    "paused": bid in paused,
                    "calls_valid": sum(g["calls_valid"] for g in rows),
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
                else sum(x["remaining"] for x in bucket_items if x["claimed"])
            ),
            "buckets": bucket_items,
            "lifetime_total_limit": db.UNLIMITED,
            "lifetime_total_used": int(key_row.get("total_used", 0)),
            "expires_at": key_row.get("expires_at"),
            "status": self._compute_key_status_label(key_row, now=ts),
            "save_payload": policy["save_payload"],
        }
