from __future__ import annotations

import sqlite3
from typing import Any

from .. import db
from ..ua_security import UAVerdict


class UsersKeysMixin:
    # ------------------------------------------------------------------ Discord Users & Keys

    def get_activation_cycle_days(self) -> int:
        raw = (self.get_setting("portal_activation_days", "7") or "7").strip()
        try:
            return max(0, int(float(raw)))
        except ValueError:
            return 7

    def build_activation_snapshot(
        self,
        user: dict[str, Any],
        *,
        now: float | None = None,
        cycle_days: int | None = None,
    ) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        days = self.get_activation_cycle_days() if cycle_days is None else max(0, int(cycle_days))
        required = days > 0
        act_at = float(user.get("activated_at") or 0.0)
        act_until = float(user.get("activated_until") or 0.0)
        if not required:
            return {
                "required": False,
                "active": True,
                "cycle_days": 0,
                "activated_at": act_at,
                "activated_until": act_until,
                "remaining_seconds": db.UNLIMITED,
            }
        rem = max(0, int(act_until - ts))
        return {
            "required": True,
            "active": act_until > ts,
            "cycle_days": days,
            "activated_at": act_at,
            "activated_until": act_until,
            "remaining_seconds": rem,
        }

    def _row_to_discord_user(
        self,
        r: sqlite3.Row,
        *,
        now: float | None = None,
        cycle_days: int | None = None,
    ) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        days = self.get_activation_cycle_days() if cycle_days is None else max(0, int(cycle_days))
        act_until = float(r["activated_until"] or 0.0)
        act_active = True if days <= 0 else (act_until > ts)
        return {
            "discord_id": r["discord_id"],
            "username": r["username"],
            "global_name": r["global_name"],
            "avatar": r["avatar"],
            "guild_id": r["guild_id"],
            "guild_verified_at": float(r["guild_verified_at"]),
            "guild_status": str(r["guild_status"] or "active"),
            "revoke_reason": str(r["revoke_reason"] or ""),
            "session_ver": int(r["session_ver"] or 1),
            "activated_at": float(r["activated_at"] or 0.0),
            "activated_until": act_until,
            "activation_active": act_active,
            "reverify_backoff_until": float(r["reverify_backoff_until"] or 0.0),
            "has_oauth_token": bool(r["oauth_refresh_token_enc"] or r["oauth_access_token_enc"]),
            "tier_id": r["tier_id"],
            "roles": db._json_loads(r["roles_json"], []),
            "custom_total_limit": r["custom_total_limit"],
            "custom_bucket_limits": db._json_loads(r["custom_bucket_limits_json"], None)
            if r["custom_bucket_limits_json"] is not None
            else None,
            "custom_rpm_limit": r["custom_rpm_limit"],
            "is_banned": bool(r["is_banned"]),
            "ban_reason": r["ban_reason"],
            "banned_at": float(r["updated_at"]) if r["is_banned"] else 0.0,
            "note": r["note"],
            "recent_uas": db._json_loads(r["recent_uas_json"], []),
            "ua_flag_count": int(r["ua_flag_count"] or 0),
            "last_flagged_ua": str(r["last_flagged_ua"] or ""),
            "penalty_stacks": int(r["penalty_stacks"] or 0),
            "application_frozen": bool(r["application_frozen"] or int(r["penalty_stacks"] or 0) >= db.FREEZE_PENALTY_STACKS),
            "freeze_reason": str(r["freeze_reason"] or ""),
            "daily_loss_streak": int(r["daily_loss_streak"] or 0)
            if str(r["loss_streak_date"] or "") == db.pt_date_key(ts)
            else 0,
            "created_at": float(r["created_at"]),
            "updated_at": float(r["updated_at"]),
        }

    def _row_to_key(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "key_value": r["key_value"],
            "key_preview": db.mask_api_key(r["key_value"]),
            "key_id": r["key_id"],
            "owner_type": r["owner_type"],
            "discord_id": r["discord_id"],
            "name": r["name"],
            "enabled": bool(r["enabled"]),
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

    def issue_or_get_discord_key(
        self,
        *,
        discord_id: str,
        username: str,
        global_name: str = "",
        avatar: str = "",
        guild_id: str = "",
        roles: list[str] | None = None,
        resolved_tier_id: str | None = None,
        access_token: str = "",
        refresh_token: str = "",
        token_expires_at: float = 0.0,
        activate_lease: bool = True,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Upsert a Discord community member, persist encrypted OAuth tokens, activate lease, and issue 1 bound API key."""
        did = str(discord_id).strip()
        if not did:
            raise ValueError("discord_id required")
        now = db.time.time()
        display = (global_name or username or did).strip()
        cycle_days = self.get_activation_cycle_days()
        lease_span = max(1, cycle_days if cycle_days > 0 else 7) * 86400.0
        aad = f"discord:{did}"
        acc_enc = db.encrypt_secret(access_token, aad=aad) if access_token else ""
        ref_enc = db.encrypt_secret(refresh_token, aad=aad) if refresh_token else ""

        with self._lock:
            conn = self._connect()
            try:
                existing_user = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                if existing_user is None:
                    tier_id = resolved_tier_id or "default"
                    act_at = now if activate_lease else 0.0
                    act_until = (now + lease_span) if activate_lease else 0.0
                    conn.execute(
                        """
                        INSERT INTO discord_users
                        (discord_id, username, global_name, avatar, guild_id, guild_verified_at,
                         guild_status, revoke_reason, session_ver, activated_at, activated_until,
                         reverify_backoff_until, oauth_access_token_enc, oauth_refresh_token_enc,
                         oauth_token_expires_at, tier_id, roles_json, is_banned, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'active', '', 1, ?, ?, 0, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            did,
                            username,
                            global_name or username,
                            avatar,
                            guild_id,
                            now,
                            act_at,
                            act_until,
                            acc_enc,
                            ref_enc,
                            float(token_expires_at or 0.0),
                            tier_id,
                            db._json_dumps(roles or []),
                            now,
                            now,
                        ),
                    )
                else:
                    tier_id = self._resolve_updated_tier_id(
                        conn,
                        current_tier_id=str(existing_user["tier_id"] or "default"),
                        resolved_tier_id=resolved_tier_id,
                    )
                    roles_json = (
                        db._json_dumps(roles)
                        if roles is not None
                        else existing_user["roles_json"]
                    )
                    act_at = now if activate_lease else float(existing_user["activated_at"] or 0.0)
                    act_until = (
                        max(float(existing_user["activated_until"] or 0.0), now + lease_span)
                        if activate_lease
                        else float(existing_user["activated_until"] or 0.0)
                    )
                    final_acc_enc = acc_enc or str(existing_user["oauth_access_token_enc"] or "")
                    final_ref_enc = ref_enc or str(existing_user["oauth_refresh_token_enc"] or "")
                    final_tok_exp = (
                        float(token_expires_at)
                        if token_expires_at > 0
                        else float(existing_user["oauth_token_expires_at"] or 0.0)
                    )
                    conn.execute(
                        """
                        UPDATE discord_users
                        SET username=?, global_name=?, avatar=?, guild_id=?, guild_verified_at=?,
                            guild_status='active', revoke_reason='', reverify_backoff_until=0,
                            activated_at=?, activated_until=?,
                            oauth_access_token_enc=?, oauth_refresh_token_enc=?, oauth_token_expires_at=?,
                            tier_id=?, roles_json=?, updated_at=?
                        WHERE discord_id=?
                        """,
                        (
                            username,
                            global_name or username,
                            avatar,
                            guild_id or existing_user["guild_id"],
                            now,
                            act_at,
                            act_until,
                            final_acc_enc,
                            final_ref_enc,
                            final_tok_exp,
                            tier_id,
                            roles_json,
                            now,
                            did,
                        ),
                    )

                key_row = conn.execute(
                    "SELECT * FROM api_keys WHERE owner_type='discord' AND discord_id=? ORDER BY id ASC LIMIT 1",
                    (did,),
                ).fetchone()
                if key_row is None:
                    kv = self._generate_key_value("sk-egg-")
                    kid = db.compute_key_id(kv)
                    conn.execute(
                        """
                        INSERT INTO api_keys
                        (key_value, key_id, owner_type, discord_id, name, enabled, allow_web_search,
                         save_payload, created_at, updated_at)
                        VALUES (?, ?, 'discord', ?, ?, 1, 1, 0, ?, ?)
                        """,
                        (kv, kid, did, f"DC:{display}", now, now),
                    )
                    key_row = conn.execute(
                        "SELECT * FROM api_keys WHERE key_id = ?", (kid,)
                    ).fetchone()
                user_row = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                conn.commit()
                assert user_row is not None and key_row is not None
                return self._row_to_discord_user(user_row, now=now, cycle_days=cycle_days), self._row_to_key(key_row)
            finally:
                conn.close()

    @staticmethod
    def _resolve_updated_tier_id(
        conn: sqlite3.Connection,
        *,
        current_tier_id: str,
        resolved_tier_id: str | None,
    ) -> str:
        """Sync role-mapped tiers dynamically while preserving admin-assigned non-role VIP tiers."""
        if resolved_tier_id is None:
            return current_tier_id or "default"
        if resolved_tier_id != "default":
            return resolved_tier_id
        if not current_tier_id or current_tier_id == "default":
            return "default"
        cur_tier = conn.execute(
            "SELECT discord_role_id FROM quota_tiers WHERE id = ?",
            (current_tier_id,),
        ).fetchone()
        if cur_tier is None or cur_tier["discord_role_id"]:
            return "default"
        return current_tier_id

    def activate_discord_lease(self, discord_id: str, *, now: float | None = None) -> dict[str, Any] | None:
        """Extend a Discord user's portal activation lease by 1 full cycle."""
        did = str(discord_id).strip()
        ts = db.time.time() if now is None else float(now)
        cycle_days = self.get_activation_cycle_days()
        lease_span = max(1, cycle_days if cycle_days > 0 else 7) * 86400.0
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE discord_users
                    SET activated_at=?, activated_until=?, guild_status='active', revoke_reason='', updated_at=?
                    WHERE discord_id=?
                    """,
                    (ts, ts + lease_span, ts, did),
                )
                conn.commit()
                if cur.rowcount <= 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                return self._row_to_discord_user(row, now=ts, cycle_days=cycle_days) if row else None
            finally:
                conn.close()

    def save_discord_oauth_tokens(
        self,
        discord_id: str,
        *,
        access_token: str,
        refresh_token: str,
        token_expires_at: float,
    ) -> None:
        did = str(discord_id).strip()
        if not did:
            return
        aad = f"discord:{did}"
        acc_enc = db.encrypt_secret(access_token, aad=aad) if access_token else ""
        ref_enc = db.encrypt_secret(refresh_token, aad=aad) if refresh_token else ""
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE discord_users
                    SET oauth_access_token_enc=?, oauth_refresh_token_enc=?, oauth_token_expires_at=?, updated_at=?
                    WHERE discord_id=?
                    """,
                    (acc_enc, ref_enc, float(token_expires_at), now, did),
                )
                conn.commit()
            finally:
                conn.close()

    def get_discord_oauth_tokens(self, discord_id: str) -> dict[str, Any]:
        did = str(discord_id).strip()
        if not did:
            return {"access_token": "", "refresh_token": "", "token_expires_at": 0.0}
        aad = f"discord:{did}"
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT oauth_access_token_enc, oauth_refresh_token_enc, oauth_token_expires_at
                    FROM discord_users WHERE discord_id = ?
                    """,
                    (did,),
                ).fetchone()
                if row is None:
                    return {"access_token": "", "refresh_token": "", "token_expires_at": 0.0}
                acc = db.decrypt_secret(row["oauth_access_token_enc"], aad=aad) or ""
                ref = db.decrypt_secret(row["oauth_refresh_token_enc"], aad=aad) or ""
                return {
                    "access_token": acc,
                    "refresh_token": ref,
                    "token_expires_at": float(row["oauth_token_expires_at"] or 0.0),
                }
            finally:
                conn.close()

    def record_discord_reverify_success(
        self,
        discord_id: str,
        *,
        guild_id: str,
        roles: list[str],
        resolved_tier_id: str | None = None,
    ) -> dict[str, Any] | None:
        did = str(discord_id).strip()
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                if existing is None:
                    return None
                new_tier = self._resolve_updated_tier_id(
                    conn,
                    current_tier_id=str(existing["tier_id"] or "default"),
                    resolved_tier_id=resolved_tier_id,
                )
                conn.execute(
                    """
                    UPDATE discord_users
                    SET guild_id=?, guild_verified_at=?, guild_status='active', revoke_reason='',
                        reverify_backoff_until=0, roles_json=?, tier_id=?, updated_at=?
                    WHERE discord_id=?
                    """,
                    (
                        guild_id or existing["guild_id"],
                        now,
                        db._json_dumps(roles),
                        new_tier,
                        now,
                        did,
                    ),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                return self._row_to_discord_user(updated, now=now) if updated else None
            finally:
                conn.close()

    def set_discord_guild_status(
        self,
        discord_id: str,
        *,
        guild_status: str,
        revoke_reason: str = "",
        clear_tokens: bool = False,
    ) -> dict[str, Any] | None:
        did = str(discord_id).strip()
        status = "revoked" if guild_status == "revoked" else "active"
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                if clear_tokens:
                    conn.execute(
                        """
                        UPDATE discord_users
                        SET guild_status=?, revoke_reason=?,
                            session_ver = CASE WHEN ? = 'revoked' THEN session_ver + 1 ELSE session_ver END,
                            oauth_access_token_enc='', oauth_refresh_token_enc='', oauth_token_expires_at=0,
                            updated_at=?
                        WHERE discord_id=?
                        """,
                        (status, revoke_reason if status == "revoked" else "", status, now, did),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE discord_users
                        SET guild_status=?, revoke_reason=?,
                            session_ver = CASE WHEN ? = 'revoked' THEN session_ver + 1 ELSE session_ver END,
                            updated_at=?
                        WHERE discord_id=?
                        """,
                        (status, revoke_reason if status == "revoked" else "", status, now, did),
                    )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                return self._row_to_discord_user(updated, now=now) if updated else None
            finally:
                conn.close()

    def bump_discord_reverify_backoff(self, discord_id: str, until_ts: float) -> None:
        did = str(discord_id).strip()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE discord_users SET reverify_backoff_until=? WHERE discord_id=?",
                    (float(until_ts), did),
                )
                conn.commit()
            finally:
                conn.close()

    def rotate_discord_key(self, discord_id: str) -> dict[str, Any] | None:
        """Replace a Discord user's API key value while keeping today's daily_usage intact."""
        did = str(discord_id).strip()
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                key_row = conn.execute(
                    "SELECT * FROM api_keys WHERE owner_type='discord' AND discord_id=? ORDER BY id ASC LIMIT 1",
                    (did,),
                ).fetchone()
                if key_row is None:
                    return None
                new_val = self._generate_key_value("sk-egg-")
                new_kid = db.compute_key_id(new_val)
                conn.execute(
                    "UPDATE api_keys SET key_value=?, key_id=?, updated_at=? WHERE id=?",
                    (new_val, new_kid, now, key_row["id"]),
                )
                self.peer.rotate(conn, key_row["key_id"], new_kid, now)
                updated = conn.execute(
                    "SELECT * FROM api_keys WHERE id = ?", (key_row["id"],)
                ).fetchone()
                conn.commit()
                return self._row_to_key(updated) if updated else None
            finally:
                conn.close()

    def get_discord_user(self, discord_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (discord_id,)
                ).fetchone()
                return self._row_to_discord_user(r) if r else None
            finally:
                conn.close()

    def list_discord_users(self) -> list[dict[str, Any]]:
        now = db.time.time()
        pt_today = db.pt_date_key(now)
        cycle_days = self.get_activation_cycle_days()
        with self._lock:
            conn = self._connect()
            try:
                ip_rows = conn.execute(
                    """
                    SELECT discord_id, COUNT(DISTINCT client_ip) AS ip_cnt
                    FROM request_logs
                    WHERE pt_date=? AND discord_id IS NOT NULL AND client_ip != ''
                    GROUP BY discord_id
                    """,
                    (pt_today,),
                ).fetchall()
                ip_map = {str(r["discord_id"]): int(r["ip_cnt"] or 0) for r in ip_rows}
                users = conn.execute(
                    "SELECT * FROM discord_users ORDER BY updated_at DESC"
                ).fetchall()
                out: list[dict[str, Any]] = []
                for u in users:
                    ud = self._row_to_discord_user(u, now=now, cycle_days=cycle_days)
                    krow = conn.execute(
                        "SELECT * FROM api_keys WHERE owner_type='discord' AND discord_id=? LIMIT 1",
                        (u["discord_id"],),
                    ).fetchone()
                    ud["key"] = self._row_to_key(krow) if krow else None
                    usage_rows = conn.execute(
                        "SELECT bucket_id, success_count, error_count FROM daily_usage WHERE subject_id=? AND pt_date=?",
                        (f"discord:{u['discord_id']}", pt_today),
                    ).fetchall()
                    ud["today_usage"] = {
                        str(ur["bucket_id"]): int(ur["success_count"])
                        for ur in usage_rows
                    }
                    ud["recent_ips_count"] = ip_map.get(str(u["discord_id"]), 0)
                    out.append(ud)
                return out
            finally:
                conn.close()

    def update_discord_user(self, discord_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        now = db.time.time()
        cycle_days = self.get_activation_cycle_days()
        lease_span = max(1, cycle_days if cycle_days > 0 else 7) * 86400.0
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (discord_id,)
                ).fetchone()
                if r is None:
                    return None
                u = self._row_to_discord_user(r, now=now, cycle_days=cycle_days)
                bump_session = False
                if "tier_id" in patch and patch["tier_id"]:
                    u["tier_id"] = str(patch["tier_id"])
                if "custom_total_limit" in patch:
                    val = patch["custom_total_limit"]
                    u["custom_total_limit"] = int(val) if val not in (None, "") else None
                if "custom_bucket_limits" in patch:
                    val = patch["custom_bucket_limits"]
                    u["custom_bucket_limits"] = dict(val) if isinstance(val, dict) else None
                if "custom_rpm_limit" in patch:
                    val = patch["custom_rpm_limit"]
                    u["custom_rpm_limit"] = int(val) if val not in (None, "") else None
                if "is_banned" in patch:
                    new_ban = bool(patch["is_banned"])
                    if new_ban and not u["is_banned"]:
                        bump_session = True
                    u["is_banned"] = new_ban
                if "ban_reason" in patch:
                    u["ban_reason"] = str(patch["ban_reason"] or "")
                if "note" in patch:
                    u["note"] = str(patch["note"] or "")
                if "guild_status" in patch and patch["guild_status"] in ("active", "revoked"):
                    if patch["guild_status"] == "revoked" and u["guild_status"] != "revoked":
                        bump_session = True
                    u["guild_status"] = str(patch["guild_status"])
                    if u["guild_status"] == "active" and "revoke_reason" not in patch:
                        u["revoke_reason"] = ""
                if "revoke_reason" in patch:
                    u["revoke_reason"] = str(patch["revoke_reason"] or "")
                if patch.get("extend_activation"):
                    u["activated_at"] = now
                    u["activated_until"] = now + lease_span
                    u["guild_status"] = "active"
                    u["revoke_reason"] = ""
                if patch.get("revoke_lease"):
                    u["activated_until"] = 1.0
                    bump_session = True
                if patch.get("clear_ua_flags"):
                    u["ua_flag_count"] = 0
                    u["last_flagged_ua"] = ""
                if "penalty_stacks" in patch and patch["penalty_stacks"] is not None:
                    u["penalty_stacks"] = max(0, int(patch["penalty_stacks"]))
                    if u["penalty_stacks"] >= db.FREEZE_PENALTY_STACKS:
                        u["application_frozen"] = True
                        if not u.get("freeze_reason"):
                            u["freeze_reason"] = f"累计违规惩罚达 {u['penalty_stacks']} 层，申请资格已冻结"
                    elif "application_frozen" not in patch:
                        u["application_frozen"] = False
                        u["freeze_reason"] = ""
                if "application_frozen" in patch:
                    u["application_frozen"] = bool(patch["application_frozen"])
                    if not u["application_frozen"]:
                        u["freeze_reason"] = ""
                if "freeze_reason" in patch:
                    u["freeze_reason"] = str(patch["freeze_reason"] or "")
                if patch.get("clear_penalties"):
                    u["penalty_stacks"] = 0
                    u["application_frozen"] = False
                    u["freeze_reason"] = ""
                if patch.get("revoke_session"):
                    bump_session = True
                new_sv = int(u["session_ver"]) + (1 if bump_session else 0)

                conn.execute(
                    """
                    UPDATE discord_users
                    SET tier_id=?, custom_total_limit=?, custom_bucket_limits_json=?,
                        custom_rpm_limit=?, is_banned=?, ban_reason=?, note=?,
                        guild_status=?, revoke_reason=?, session_ver=?,
                        activated_at=?, activated_until=?,
                        ua_flag_count=?, last_flagged_ua=?,
                        penalty_stacks=?, application_frozen=?, freeze_reason=?, updated_at=?
                    WHERE discord_id=?
                    """,
                    (
                        u["tier_id"],
                        u["custom_total_limit"],
                        db._json_dumps(u["custom_bucket_limits"])
                        if u["custom_bucket_limits"] is not None
                        else None,
                        u["custom_rpm_limit"],
                        1 if u["is_banned"] else 0,
                        u["ban_reason"],
                        u["note"],
                        u["guild_status"],
                        u["revoke_reason"],
                        new_sv,
                        u["activated_at"],
                        u["activated_until"],
                        u["ua_flag_count"],
                        u["last_flagged_ua"],
                        int(u.get("penalty_stacks", 0)),
                        1 if u.get("application_frozen", False) else 0,
                        u.get("freeze_reason", ""),
                        now,
                        discord_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_discord_user(discord_id)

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
        now = db.time.time()
        kv = db.normalize_api_key(key_value) if key_value else self._generate_key_value(prefix)
        kid = db.compute_key_id(kv)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO api_keys
                    (key_value, key_id, owner_type, discord_id, name, enabled, allow_web_search,
                     expires_at, total_limit, total_used, daily_total_override, bucket_limits_override_json,
                     rpm_override, allowed_models_json, allowed_account_tiers_json, save_payload,
                     created_at, updated_at)
                    VALUES (?, ?, 'manual', NULL, ?, 1, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        kv,
                        kid,
                        (name or "friend").strip(),
                        1 if allow_web_search else 0,
                        float(expires_at) if expires_at is not None else None,
                        int(total_limit),
                        int(daily_total_override) if daily_total_override is not None else None,
                        db._json_dumps(bucket_limits_override)
                        if bucket_limits_override is not None
                        else None,
                        int(rpm_override) if rpm_override is not None else None,
                        db._json_dumps(allowed_models or []),
                        db._json_dumps(allowed_account_tiers or []),
                        1 if save_payload else 0,
                        now,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM api_keys WHERE key_id = ?", (kid,)
                ).fetchone()
                conn.commit()
                assert row is not None
                return self._row_to_key(row)
            finally:
                conn.close()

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
        tlim = int(kd.get("total_limit", db.UNLIMITED))
        if tlim != db.UNLIMITED and int(kd.get("total_used", 0)) >= tlim:
            return "exhausted"
        return "active"

    def get_key_by_id(self, row_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM api_keys WHERE id = ?", (row_id,)).fetchone()
                return self._row_to_key(r) if r else None
            finally:
                conn.close()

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
                return self._row_to_key(r) if r else None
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
                    k["enabled"] = bool(patch["enabled"])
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
        """Evaluate client User-Agent, record telemetry, and enforce policy for Discord community keys.

        Admin manual keys (`owner_type != 'discord'`) and local loopback ops probes (`127.0.0.1` / `::1`)
        are exempt from both UA blocking and community `observed_user_agents` risk-board pollution.
        """
        ts = db.time.time() if now is None else float(now)
        pol = self.get_ua_security_policy()
        norm_ua = db.normalize_ua(client_ua)
        is_discord_key = key_row.get("owner_type") == "discord" and bool(str(key_row.get("discord_id") or "").strip())
        if not is_discord_key or self._is_loopback_client_ip(client_ip):
            return db.UAVerdict(
                allowed=True,
                flagged=False,
                matched_rule="",
                normalized_ua=norm_ua,
                mode=pol["mode"],
            )

        verdict = db.evaluate_user_agent(
            client_ua,
            mode=pol["mode"],
            denylist=pol["denylist_patterns"],
            allowlist=pol["allowlist_patterns"],
        )
        did = str(key_row.get("discord_id") or "").strip()

        with self._lock:
            conn = self._connect()
            try:
                obs = conn.execute(
                    "SELECT sample_discord_ids_json FROM observed_user_agents WHERE user_agent = ?",
                    (norm_ua,),
                ).fetchone()
                samples: list[str] = db._json_loads(obs["sample_discord_ids_json"], []) if obs else []
                if did and did not in samples:
                    samples = (samples + [did])[-50:]
                conn.execute(
                    """
                    INSERT INTO observed_user_agents
                    (user_agent, request_count, flagged_count, last_seen, sample_discord_ids_json)
                    VALUES (?, 1, ?, ?, ?)
                    ON CONFLICT(user_agent) DO UPDATE SET
                        request_count = request_count + 1,
                        flagged_count = flagged_count + ?,
                        last_seen = excluded.last_seen,
                        sample_discord_ids_json = excluded.sample_discord_ids_json
                    """,
                    (
                        norm_ua,
                        1 if verdict.flagged else 0,
                        ts,
                        db._json_dumps(samples),
                        1 if verdict.flagged else 0,
                    ),
                )
                if did:
                    urow = conn.execute(
                        "SELECT recent_uas_json, ua_flag_count, last_flagged_ua FROM discord_users WHERE discord_id = ?",
                        (did,),
                    ).fetchone()
                    if urow is not None:
                        recent_uas: list[str] = db._json_loads(urow["recent_uas_json"], [])
                        recent_uas = [norm_ua] + [x for x in recent_uas if x != norm_ua]
                        recent_uas = recent_uas[:5]
                        flag_cnt = int(urow["ua_flag_count"] or 0) + (1 if verdict.flagged else 0)
                        last_flag = norm_ua if verdict.flagged else str(urow["last_flagged_ua"] or "")
                        conn.execute(
                            """
                            UPDATE discord_users
                            SET recent_uas_json=?, ua_flag_count=?, last_flagged_ua=?
                            WHERE discord_id=?
                            """,
                            (db._json_dumps(recent_uas), flag_cnt, last_flag, did),
                        )
                conn.commit()
            finally:
                conn.close()

        return verdict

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
