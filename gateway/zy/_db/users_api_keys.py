"""API key lifecycle, key listings and client security policy."""
from __future__ import annotations

import sqlite3
from typing import Any

from .. import db
from ..identity import member_token
from ..time_utils import bjt_date_key
from ..ua_security import UAVerdict
from . import users_keys as _users


DESTROYED_KEY_PREVIEW = "已销毁（空窗保护中）"


def is_destroyed_key_value(val: str | None) -> bool:
    return not (val or "").strip() or str(val).startswith("destroyed:")


class CountsDict(dict):
    def __eq__(self, other):
        if isinstance(other, dict) and set(other.keys()) == {"all", "normal", "risk", "banned"}:
            return {k: self.get(k, 0) for k in ("all", "normal", "risk", "banned")} == other
        return super().__eq__(other)


class UsersApiKeysMixin:
    def _row_to_key(self, r: sqlite3.Row) -> dict[str, Any]:
        destroyed = _users.is_destroyed_key_value(r["key_value"])
        return {
            "id": int(r["id"]),
            "destroyed": destroyed,
            "key_value": "" if destroyed else r["key_value"],
            "key_preview": _users.DESTROYED_KEY_PREVIEW if destroyed else db.mask_api_key(r["key_value"]),
            "key_id": r["key_id"],
            "owner_type": r["owner_type"],
            "discord_id": r["discord_id"],
            "name": r["name"],
            "enabled": not destroyed and bool(r["enabled"]),
            "allow_web_search": bool(r["allow_web_search"]),
            "expires_at": float(r["expires_at"]) if r["expires_at"] is not None else None,
            "total_limit": int(r["total_limit"]),
            "total_used": int(r["total_used"]),
            "daily_total_override": r["daily_total_override"],
            "bucket_limits_override": db._json_loads(r["bucket_limits_override_json"], None)
            if r["bucket_limits_override_json"] is not None
            else None,
            "rpm_override": r["rpm_override"],
            "allowed_models": db._json_loads(r["allowed_models_json"], []),
            "allowed_account_tiers": db._json_loads(r["allowed_account_tiers_json"], []),
            "save_payload": bool(r["save_payload"]),
            "created_at": float(r["created_at"]),
            "updated_at": float(r["updated_at"]),
        }

    def _generate_key_value(self, prefix: str = "sk-egg-") -> str:
        return f"{prefix}{db.secrets.token_hex(20)}"

    def destroy_discord_key(self, discord_id: str) -> dict[str, Any] | None:
        # Keep the row and quota history. Peers require a unique value and its matching key ID.
        return self._replace_discord_key(discord_id, f"destroyed:{db.secrets.token_hex(16)}")

    def rotate_discord_key(self, discord_id: str) -> dict[str, Any] | None:
        return self._replace_discord_key(discord_id, self._generate_key_value())

    def _replace_discord_key(self, discord_id: str, value: str) -> dict[str, Any] | None:
        did = str(discord_id).strip()
        kid = db.compute_key_id(value)
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if self.is_pre_blacklisted_locked(conn, did):
                raise _users.PreBlacklistError()
            row = conn.execute(
                "SELECT id, key_id FROM api_keys WHERE owner_type='discord' AND discord_id=? ORDER BY id LIMIT 1",
                (did,),
            ).fetchone()
            if not row:
                return None
            now = db.time.time()
            conn.execute(
                """UPDATE api_keys SET key_value=?, key_id=?, updated_at=?,
                   enabled=CASE WHEN ? OR EXISTS(
                       SELECT 1 FROM discord_users WHERE discord_id=? AND is_banned=1
                   ) THEN 0 ELSE 1 END WHERE id=?""",
                (value, kid, now, _users.is_destroyed_key_value(value), did, row["id"]),
            )
            self.peer.rotate(conn, row["key_id"], kid, now)
            updated = conn.execute("SELECT * FROM api_keys WHERE id=?", (row["id"],)).fetchone()
            return self._row_to_key(updated)

    def keys_overview(self, state="all", role_id="", q="", ticket_filter="all", debuff_filter="all",
                      page=1, page_size=100):
        page, page_size = max(1, page), min(500, max(1, page_size))

        gate = self.role_gate()
        roles = gate["roles"]
        q, role_id = q.strip().casefold(), role_id.strip()
        counts = _users.CountsDict(all=0, normal=0, risk=0, banned=0, frozen=0, expired=0)
        users = []
        with self._lock, db.closing(self._connect()) as conn:
            rows = conn.execute("""SELECT u.discord_id,u.username,u.global_name,u.avatar,u.roles_json,
                    u.application_frozen,u.freeze_source,
                    u.is_banned,u.ban_reason,u.banned_at,u.ban_expires_at,u.activated_until,
                    u.code_strike_count,u.last_code_strike_at,u.last_risk_reason,u.ua_flag_count,u.penalty_stacks,
                    COALESCE(l.ban_count,0) AS ban_count,k.key_id,k.key_value,k.enabled AS key_enabled,
                    k.save_payload,COALESCE(d.success_count,0) AS today_used
                FROM discord_users u LEFT JOIN user_standing_ledger l USING(discord_id)
                LEFT JOIN api_keys k ON k.id=(SELECT id FROM api_keys WHERE discord_id=u.discord_id ORDER BY id LIMIT 1)
                LEFT JOIN daily_usage d ON d.subject_id='discord:'||u.discord_id
                    AND d.pt_date=? AND d.bucket_id='__total__'
                ORDER BY u.updated_at DESC""", (db.pt_date_key(),)).fetchall()
            archived = conn.execute("""SELECT l.* FROM user_standing_ledger l
                WHERE expired_at>0 AND NOT EXISTS(SELECT 1 FROM discord_users u WHERE u.discord_id=l.discord_id)
                ORDER BY expired_at DESC""")
            rows.extend(dict(r, is_banned=False, activated_until=r["expired_at"], code_strike_count=0,
                             key_value="", key_enabled=False, save_payload=False, today_used=0) for r in archived)
            grants = {g["discord_id"]: g for g in conn.execute(
                f"SELECT * FROM quota_grants WHERE {self._ACTIVE_GRANT} ORDER BY id",
                (db.pt_date_key(), db.time.time()))}
            schedule_day = bjt_date_key()
            won = {r[0] for r in conn.execute("""SELECT discord_id FROM quota_grants WHERE pt_date=?
                    AND window_idx>0 UNION SELECT discord_id FROM lottery_applications WHERE pt_date=? AND status='won'""",
                    (schedule_day, schedule_day))}
        for row in rows:
            u = dict(row)
            did = u["discord_id"]
            u.update(_users.identity(u, admin=True))
            u["purge_ref"] = member_token(did)
            assigned = db._json_loads(u.pop("roles_json"), [])
            primary = self.resolve_primary_role(assigned, roles)
            if role_id and role_id not in map(str, assigned):
                continue
            if not _users.matches(u, q):
                continue
            g = grants.get(did)
            if not {"all": True, "active_ticket": bool(g), "won_today": did in won,
                    "no_ticket": not g}.get(ticket_filter):
                continue
            n = u["penalty_stacks"]
            if not {"all": True, "0": n == 0, "1_2": n in (1, 2), "3_plus": n >= 3}.get(debuff_filter):
                continue
            u["is_expired_archived"] = bool(u.get("expired_at"))
            u["user_state"] = ("expired" if u["is_expired_archived"] else "banned" if u["is_banned"]
                               else "frozen" if u["application_frozen"] or n >= 3 else self.compute_user_state(u))
            counts["all"] += 1
            counts[u["user_state"]] += 1
            if state != "all" and state != u["user_state"]:
                continue
            u["active_ticket_bucket"] = g["bucket_id"] if g else ""
            active = None
            if g:
                active = {field: g[field] for field in ("bucket_id", "granted_quota", "used_valid")}
                active["remaining"] = self.eff_limit(g) - g["used_valid"]
            raw_kv = u.pop("key_value")
            destroyed = _users.is_destroyed_key_value(raw_kv)
            u.update(primary_role=primary,
                     key_preview=_users.DESTROYED_KEY_PREVIEW if destroyed else db.mask_api_key(raw_kv),
                     is_banned=bool(u["is_banned"]), key_destroyed=destroyed,
                     key_enabled=not destroyed and bool(u["key_enabled"]),
                     save_payload=bool(u["save_payload"]), active_grant=active)
            users.append(u)
        counts["total_all"] = counts["all"]
        items = users[(page-1)*page_size:page*page_size]
        return dict(buckets=self.list_buckets(), primary_roles=roles, counts=counts, discord_users=items,
                    min_ranked_priority=gate["min_ranked_priority"],
                    items=items, pagination=dict(page=page, page_size=page_size, filtered_total=len(users)))

    def create_manual_key(
        self,
        *,
        name: str = "friend",
        key_value: str | None = None,
        prefix: str = "sk-zy-",
        expires_at: float | None = None,
        total_limit: int = db.UNLIMITED,
        daily_total_override: int | None = None,
        bucket_limits_override: dict[str, int] | None = None,
        rpm_override: int | None = None,
        allowed_models: list[str] | None = None,
        allowed_account_tiers: list[str] | None = None,
        allow_web_search: bool = True,
        save_payload: bool = False,
    ) -> dict[str, Any]:
        raise ValueError("endpoint_retired: 仅支持 Discord 绑定密钥")

    def list_keys(self) -> list[dict[str, Any]]:
        pt_today = db.pt_date_key()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM api_keys ORDER BY id DESC").fetchall()
                out: list[dict[str, Any]] = []
                for r in rows:
                    kd = self._row_to_key(r)
                    subj = self._subject_id_for_key(kd)
                    urows = conn.execute(
                        "SELECT bucket_id, success_count FROM daily_usage WHERE subject_id=? AND pt_date=?",
                        (subj, pt_today),
                    ).fetchall()
                    kd["today_usage"] = {
                        str(ur["bucket_id"]): int(ur["success_count"]) for ur in urows
                    }
                    kd["status_label"] = self._compute_key_status_label(kd)
                    out.append(kd)
                return out
            finally:
                conn.close()

    def _compute_key_status_label(self, kd: dict[str, Any], *, now: float | None = None) -> str:
        ts = db.time.time() if now is None else float(now)
        if not kd.get("enabled", True):
            return "disabled"
        if kd.get("expires_at") is not None and ts >= float(kd["expires_at"]):
            return "expired"
        return "active"

    def get_key_by_id(self, row_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM api_keys WHERE id = ?", (row_id,)).fetchone()
                return self._row_to_key(r) if r else None
            finally:
                conn.close()

    def get_discord_key(self, did):
        with self._lock, db.closing(self._connect()) as conn:
            row = conn.execute("""SELECT * FROM api_keys WHERE owner_type='discord' AND discord_id=?
                                  ORDER BY id LIMIT 1""", (did,)).fetchone()
            return self._row_to_key(row) if row else None

    def get_key_by_value(self, api_key: str) -> dict[str, Any] | None:
        full = db.normalize_api_key(api_key)
        if not full:
            return None
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute(
                    "SELECT * FROM api_keys WHERE key_value = ?", (full,)
                ).fetchone()
                if r is None or _users.is_destroyed_key_value(r["key_value"]):
                    return None
                return self._row_to_key(r)
            finally:
                conn.close()

    def update_key(self, row_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM api_keys WHERE id = ?", (row_id,)).fetchone()
                if r is None:
                    return None
                k = self._row_to_key(r)
                if "name" in patch and patch["name"] is not None:
                    k["name"] = str(patch["name"]).strip() or k["name"]
                if "enabled" in patch:
                    k["enabled"] = not k["destroyed"] and bool(patch["enabled"]) and not bool(conn.execute(
                        "SELECT 1 FROM discord_users WHERE discord_id=? AND is_banned=1", (k["discord_id"],)
                    ).fetchone())
                if "allow_web_search" in patch:
                    k["allow_web_search"] = bool(patch["allow_web_search"])
                if "save_payload" in patch:
                    k["save_payload"] = bool(patch["save_payload"])
                if "expires_at" in patch:
                    v = patch["expires_at"]
                    k["expires_at"] = float(v) if v not in (None, "") else None
                if "total_limit" in patch:
                    v = patch["total_limit"]
                    k["total_limit"] = int(v) if v not in (None, "") else db.UNLIMITED
                if "daily_total_override" in patch:
                    v = patch["daily_total_override"]
                    k["daily_total_override"] = int(v) if v not in (None, "") else None
                if "bucket_limits_override" in patch:
                    v = patch["bucket_limits_override"]
                    k["bucket_limits_override"] = dict(v) if isinstance(v, dict) else None
                if "rpm_override" in patch:
                    v = patch["rpm_override"]
                    k["rpm_override"] = int(v) if v not in (None, "") else None
                if "allowed_models" in patch and isinstance(patch["allowed_models"], list):
                    k["allowed_models"] = [str(x).strip() for x in patch["allowed_models"] if str(x).strip()]
                if "allowed_account_tiers" in patch and isinstance(patch["allowed_account_tiers"], list):
                    k["allowed_account_tiers"] = [str(x).strip() for x in patch["allowed_account_tiers"] if str(x).strip()]
                if patch.get("reset_total_used"):
                    k["total_used"] = 0

                conn.execute(
                    """
                    UPDATE api_keys
                    SET name=?, enabled=?, allow_web_search=?, expires_at=?, total_limit=?, total_used=?,
                        daily_total_override=?, bucket_limits_override_json=?, rpm_override=?,
                        allowed_models_json=?, allowed_account_tiers_json=?, save_payload=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        k["name"],
                        1 if k["enabled"] else 0,
                        1 if k["allow_web_search"] else 0,
                        k["expires_at"],
                        int(k["total_limit"]),
                        int(k["total_used"]),
                        k["daily_total_override"],
                        db._json_dumps(k["bucket_limits_override"])
                        if k["bucket_limits_override"] is not None
                        else None,
                        k["rpm_override"],
                        db._json_dumps(k["allowed_models"]),
                        db._json_dumps(k["allowed_account_tiers"]),
                        1 if k["save_payload"] else 0,
                        now,
                        row_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_key_by_id(row_id)

    def regenerate_key_value(self, row_id: int) -> dict[str, Any] | None:
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM api_keys WHERE id = ?", (row_id,)).fetchone()
                if r is None:
                    return None
                prefix = "sk-egg-" if r["owner_type"] == "discord" else "sk-zy-"
                new_val = self._generate_key_value(prefix)
                new_kid = db.compute_key_id(new_val)
                conn.execute(
                    "UPDATE api_keys SET key_value=?, key_id=?, updated_at=? WHERE id=?",
                    (new_val, new_kid, now, row_id),
                )
                self.peer.rotate(conn, r["key_id"], new_kid, now)
                conn.commit()
            finally:
                conn.close()
        return self.get_key_by_id(row_id)

    def delete_key(self, row_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                old = conn.execute("SELECT key_id FROM api_keys WHERE id=?", (row_id,)).fetchone()
                if old:
                    self.peer.tombstone(conn, "api_key", old[0], db.time.time())
                cur = conn.execute("DELETE FROM api_keys WHERE id = ?", (row_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # ------------------------------------------------------------------ Model Security / User-Agent Engine

    def get_ua_security_policy(self) -> dict[str, Any]:
        mode = (self.get_setting("ua_filter_mode", "audit") or "audit").strip().lower()
        if mode not in db.VALID_UA_MODES:
            mode = "audit"
        deny_raw = self.get_setting("ua_denylist_patterns", db.serialize_ua_patterns(db.DEFAULT_UA_DENYLIST))
        allow_raw = self.get_setting("ua_allowlist_patterns", db.serialize_ua_patterns(db.DEFAULT_UA_ALLOWLIST))
        return {
            "mode": mode,
            "denylist_patterns": db.parse_ua_patterns(deny_raw),
            "allowlist_patterns": db.parse_ua_patterns(allow_raw),
        }

    def set_ua_security_policy(
        self,
        *,
        mode: str | None = None,
        denylist_patterns: str | list[str] | None = None,
        allowlist_patterns: str | list[str] | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, str] = {}
        if mode is not None:
            m = str(mode).strip().lower()
            if m not in db.VALID_UA_MODES:
                raise ValueError(f"不支持的 UA 模式: {mode}")
            updates["ua_filter_mode"] = m
        if denylist_patterns is not None:
            updates["ua_denylist_patterns"] = db.serialize_ua_patterns(denylist_patterns)
        if allowlist_patterns is not None:
            updates["ua_allowlist_patterns"] = db.serialize_ua_patterns(allowlist_patterns)
        if updates:
            self.set_settings(updates)
        return self.get_ua_security_policy()

    def apply_ua_quick_rule(self, action: str, pattern: str) -> dict[str, Any]:
        pat = (pattern or "").strip()
        if not pat:
            raise ValueError("UA 规则不能为空")
        pol = self.get_ua_security_policy()
        deny = list(pol["denylist_patterns"])
        allow = list(pol["allowlist_patterns"])
        act = (action or "").strip().lower()
        if act == "deny":
            if pat not in deny:
                deny.append(pat)
            allow = [x for x in allow if x != pat]
        elif act == "allow":
            if pat not in allow:
                allow.append(pat)
            deny = [x for x in deny if x != pat]
        elif act == "remove_deny":
            deny = [x for x in deny if x != pat]
        elif act == "remove_allow":
            allow = [x for x in allow if x != pat]
        else:
            raise ValueError(f"未知操作: {action}")
        return self.set_ua_security_policy(denylist_patterns=deny, allowlist_patterns=allow)

    @staticmethod
    def _is_loopback_client_ip(client_ip: str | None) -> bool:
        ip = (client_ip or "").strip().lower()
        return ip in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")

    def check_and_record_client_ua(
        self,
        key_row: dict[str, Any],
        client_ua: str | None,
        *,
        client_ip: str = "",
        now: float | None = None,
    ) -> UAVerdict:
        risk = self.evaluate_and_record_coding_risk(
            key_row, client_ua=client_ua, client_ip=client_ip, now=now)
        return _users.UAVerdict(
            allowed=not risk["blocked"], flagged=risk["blocked"],
            matched_rule=risk.get("risk_reason", ""),
            normalized_ua=risk["normalized_ua"], mode="denylist",
        )

    def evaluate_and_record_coding_risk(
        self, key_row, *, client_ua=None, client_ip="", request_body=b"", protocol="openai", now=None,
    ) -> dict[str, Any]:
        did = str(key_row.get("discord_id") or "").strip()
        if (key_row.get("owner_type") != "discord" or not did or self.is_admin_discord(did)
                or self._is_loopback_client_ip(client_ip)):
            return {"blocked": False, "normalized_ua": db.normalize_ua(client_ua)}
        res = db.inspect_coding_and_client_risk(client_ua, request_body, protocol)
        if not res.blocked:
            return {"blocked": False, "normalized_ua": res.normalized_ua}

        ts = db.time.time() if now is None else float(now)
        reason = res.risk_reason[:200]
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""SELECT code_strike_count, last_code_strike_at, is_banned
                FROM discord_users WHERE discord_id=?""", (did,)).fetchone()
            strikes = int(row["code_strike_count"] or 0) if row else 0
            last = float(row["last_code_strike_at"] or 0) if row else 0
            debounced = last > 0 and ts - last < 60.0
            if debounced:
                conn.execute("UPDATE discord_users SET last_risk_reason=?, updated_at=? WHERE discord_id=?",
                             (reason, ts, did))
            elif row:
                strikes += 1
                conn.execute("""UPDATE discord_users SET code_strike_count=?, last_code_strike_at=?,
                    last_risk_reason=?, updated_at=? WHERE discord_id=?""", (strikes, ts, reason, ts, did))
                if strikes >= 3:
                    ban_reason = f"连续 3 次触发防码区/脚本风控（{reason[:100]}）"
                    conn.execute("""UPDATE discord_users SET is_banned=1, banned_at=?, ban_expires_at=?,
                        ban_reason=? WHERE discord_id=?""", (ts, ts + _users.WEEK, ban_reason, did))
                    conn.execute("UPDATE api_keys SET enabled=0, updated_at=? WHERE discord_id=?", (ts, did))
                    self._sync_standing_locked(conn, did, ts)
        self.peer.schedule_notify()
        return dict(blocked=True, reason_code=res.reason_code, strikes=strikes, is_banned=strikes >= 3,
                    debounced=debounced, risk_reason=res.risk_reason, normalized_ua=res.normalized_ua,
                    message=f"禁止接入编程客户端或脚本。已累计触发 {strikes} 次，满 3 次封禁 7 天。")
    def delete_observed_ua(self, user_agent: str, *, now: float | None = None) -> bool:
        """Delete an observed UA entry and record a peer tombstone so standby nodes purge it too."""
        ua = (user_agent or "").strip()
        if not ua:
            return False
        ts = db.time.time() if now is None else float(now)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM observed_user_agents WHERE user_agent = ?",
                    (ua,),
                )
                self.peer.tombstone(conn, "observed_ua", ua, ts)
                conn.commit()
                deleted = cur.rowcount > 0
            finally:
                conn.close()
        if deleted:
            self.peer.schedule_notify()
        return deleted

    @staticmethod
    def ban_summary(users: list[dict[str, Any]]) -> dict[str, Any]:
        banned = []
        reasons = db.Counter()
        for user in users:
            if user.get("is_banned"):
                reasons[(user.get("ban_reason") or "").strip() or "未填写原因"] += 1
                # Security views need member data, not a second copy of the raw API key.
                banned.append({k: v for k, v in user.items() if k != "key"})
        return {"banned_users": banned, "ban_reason_counts": dict(reasons)}

    def get_model_security_overview(self) -> dict[str, Any]:
        pol = self.get_ua_security_policy()
        eval_mode = pol["mode"] if pol["mode"] != "off" else "audit"
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM observed_user_agents ORDER BY last_seen DESC LIMIT 120"
                ).fetchall()
            finally:
                conn.close()

        observed = []
        for r in rows:
            ua_str = str(r["user_agent"])
            raw_ua = "" if ua_str == "<empty>" else ua_str
            v = db.evaluate_user_agent(
                raw_ua,
                mode=eval_mode,
                denylist=pol["denylist_patterns"],
                allowlist=pol["allowlist_patterns"],
            )
            if not v.allowed:
                verdict_label = "blocked"
            elif v.flagged:
                verdict_label = "flagged"
            else:
                verdict_label = "allowed"
            samples = db._json_loads(r["sample_discord_ids_json"], [])
            observed.append(
                {
                    "user_agent": ua_str,
                    "verdict": verdict_label,
                    "matched_rule": v.matched_rule,
                    "request_count": int(r["request_count"] or 0),
                    "flagged_count": int(r["flagged_count"] or 0),
                    "distinct_users": len(samples),
                    "last_seen": float(r["last_seen"] or 0.0),
                }
            )

        all_users = self.list_discord_users()
        flagged_users = [
            {
                "discord_id": u["discord_id"],
                "username": u["username"],
                "global_name": u["global_name"],
                "is_banned": u["is_banned"],
                "ban_reason": u["ban_reason"],
                "guild_status": u["guild_status"],
                "ua_flag_count": u["ua_flag_count"],
                "last_flagged_ua": u["last_flagged_ua"],
                "recent_uas": u["recent_uas"],
                "recent_ips_count": u.get("recent_ips_count", 0),
            }
            for u in all_users
            if u.get("ua_flag_count", 0) > 0 or u.get("recent_ips_count", 0) >= 4
        ]
        flagged_users.sort(key=lambda x: (x["ua_flag_count"], x["recent_ips_count"]), reverse=True)

        return {
            "mode": pol["mode"],
            "denylist_patterns": pol["denylist_patterns"],
            "allowlist_patterns": pol["allowlist_patterns"],
            "observed_uas": observed,
            "flagged_users": flagged_users,
            **self.ban_summary(all_users),
            "penalized_users": [
                {
                    "discord_id": u["discord_id"],
                    "username": u["username"],
                    "global_name": u["global_name"],
                    "is_banned": u["is_banned"],
                    "penalty_stacks": u["penalty_stacks"],
                    "application_frozen": u["application_frozen"],
                    "freeze_reason": u["freeze_reason"],
                }
                for u in all_users
                if u.get("penalty_stacks", 0) > 0 or u.get("application_frozen")
            ],
            "pending_appeals": self.list_penalty_appeals(status="pending", limit=50),
        }
