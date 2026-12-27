"""Discord identity, activation, OAuth credentials and guild membership."""
from __future__ import annotations

import sqlite3
from typing import Any

from .. import db
from . import users_keys as _users
from .layout_prefs import layout_subject, next_version, save_subject


class UsersIdentityMixin:
    def get_activation_cycle_days(self) -> int:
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
        required = days > 0 and not self.is_admin_discord(user.get("discord_id"))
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
        act_active = days <= 0 or act_until > ts or self.is_admin_discord(r["discord_id"])
        user = {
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
            "banned_at": float(r["banned_at"] or 0),
            "ban_expires_at": float(r["ban_expires_at"] or 0),
            "code_strike_count": int(r["code_strike_count"] or 0),
            "last_code_strike_at": float(r["last_code_strike_at"] or 0),
            "last_risk_reason": r["last_risk_reason"] or "",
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

        user["user_state"] = self.compute_user_state(user)
        return user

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
        display = _users.identity(dict(discord_id=did, global_name=global_name, username=username))["display_name"]
        cycle_days = self.get_activation_cycle_days()
        aad = f"discord:{did}"
        acc_enc = db.encrypt_secret(access_token, aad=aad) if access_token else ""
        ref_enc = db.encrypt_secret(refresh_token, aad=aad) if refresh_token else ""

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self.is_pre_blacklisted_locked(conn, did, username):
                    raise _users.PreBlacklistError()
                ledger = conn.execute("SELECT * FROM user_standing_ledger WHERE discord_id=?", (did,)).fetchone()
                standing = dict(ledger) if ledger else {}
                if standing.get("permanent_banned") or standing.get("ban_count", 0) >= 3:
                    raise _users.PermanentBanError()
                existing_user = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                if existing_user and existing_user["is_banned"]:
                    raise ValueError("account_banned")
                if existing_user and not self.is_admin_discord(did) and (
                    existing_user["activated_until"] <= now or existing_user["guild_status"] != "active"
                ):
                    reason = "guild_revoked" if existing_user["guild_status"] != "active" else "lease_expired"
                    self._delete_member_locked(conn, did, now, reason=reason)
                    standing = dict(conn.execute(
                        "SELECT * FROM user_standing_ledger WHERE discord_id=?", (did,)
                    ).fetchone())
                    # Peer tombstones include the deletion instant. A replacement must sort after it.
                    now = db.math.nextafter(now, db.math.inf)
                    existing_user = None
                purge = conn.execute("""SELECT deleted_at FROM peer_tombstones
                    WHERE entity_type='member_purge' AND entity_key=?""", (did,)).fetchone()
                if purge:
                    now = max(now, db.math.nextafter(purge[0], db.math.inf))
                subject = layout_subject(conn, "user:" + did, "portal") or {}
                reopen = subject.get("purged") or (not subject and purge is not None)
                if reopen and activate_lease:
                    save_subject(conn, "user:" + did, "portal", next_version(subject.get("subject_gen", 1)),
                                 0, 0, self.peer.config.node_id,
                                 max(now, subject.get("updated_at", 0) + 1e-6, purge[0] + 1e-6 if purge else now))
                if existing_user is None:
                    if not activate_lease:
                        raise ValueError("请重新登录。")
                    # A deleted account's signed cookies must never match its next session.
                    session_ver = db.secrets.randbelow(2**52 - 2) + 2 if standing or purge or reopen else 1
                    tier_id = resolved_tier_id or "default"
                    act_at = now if activate_lease else 0.0
                    act_until = (now + _users.WEEK) if activate_lease else 0.0
                    conn.execute(
                        """
                        INSERT INTO discord_users
                        (discord_id, username, global_name, avatar, guild_id, guild_verified_at,
                         guild_status, revoke_reason, session_ver, activated_at, activated_until,
                         reverify_backoff_until, oauth_access_token_enc, oauth_refresh_token_enc,
                         oauth_token_expires_at, tier_id, roles_json, is_banned, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'active', '', ?, ?, ?, 0, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            did,
                            username,
                            global_name or "",
                            avatar,
                            guild_id,
                            now,
                            session_ver,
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
                        now + _users.WEEK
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
                            global_name or "",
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

                if standing:
                    conn.execute("""UPDATE discord_users SET penalty_stacks=?,application_frozen=?,freeze_reason=?,
                        last_violation_at=?,last_decay_at=?,freeze_source=? WHERE discord_id=?""",
                        (standing["penalty_stacks"], standing["application_frozen"], standing["freeze_reason"],
                         standing["last_violation_at"], standing["last_decay_at"], standing["freeze_source"], did))
                self._sync_standing_locked(conn, did, now)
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
        raise ValueError("请通过 Discord 重新登录。")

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
        expected_gate_ver=None,
        expected_session_ver=None,
        expected_activated_at=None,
    ) -> dict[str, Any] | None:
        did = str(discord_id).strip()
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                if existing is None:
                    return None
                if expected_gate_ver is not None and not self._reverify_matches_locked(
                    conn, existing, expected_gate_ver=expected_gate_ver, expected_session_ver=expected_session_ver,
                    expected_activated_at=expected_activated_at,
                ):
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
        if guild_status == "revoked":
            self.kick_delete(did, reason="guild_revoked")
            return self.get_discord_user(did)
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("""UPDATE discord_users SET guild_status='active', revoke_reason='', updated_at=?
                WHERE discord_id=?""", (db.time.time(), did))
            if clear_tokens:
                conn.execute("""UPDATE discord_users SET oauth_access_token_enc='',oauth_refresh_token_enc='',
                    oauth_token_expires_at=0 WHERE discord_id=?""", (did,))
        return self.get_discord_user(did)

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
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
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
                        # Preserve the signed portal session for the appeal window.
                        conn.execute("UPDATE discord_users SET banned_at=?,ban_expires_at=? WHERE discord_id=?",
                                     (now, now + _users.WEEK, discord_id))
                        conn.execute("UPDATE api_keys SET enabled=0,updated_at=? WHERE discord_id=?", (now, discord_id))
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
                if patch.get("revoke_lease"):
                    u["activated_until"] = 1.0
                    bump_session = True
                if patch.get("clear_ua_flags") or patch.get("clear_risk"):
                    conn.execute("""UPDATE discord_users SET code_strike_count=0,last_code_strike_at=0,
                                  last_risk_reason='' WHERE discord_id=?""", (discord_id,))
                    u["ua_flag_count"] = 0
                    u["last_flagged_ua"] = ""
                if patch.get("clear_code_strikes"):
                    conn.execute("UPDATE discord_users SET code_strike_count=0,last_code_strike_at=0 WHERE discord_id=?", (discord_id,))
                target = patch.get("penalty_stacks")
                if patch.get("application_frozen") is False and target is None:
                    target = min(2, r["penalty_stacks"])
                if patch.get("clear_penalties"):
                    target = 0
                delta = int(target) - r["penalty_stacks"] if target is not None else int(patch.get("delta_stacks", 0))
                if delta:
                    self._apply_penalty_delta_locked(conn, discord_id=discord_id, pt_date=db.pt_date_key(now),
                        reason_code="admin_adjust", delta_stacks=delta,
                        snapshot=str(patch.get("reason") or patch.get("freeze_reason") or "管理员调整"), ts=now)
                    row = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (discord_id,)).fetchone()
                    for field in ("penalty_stacks", "application_frozen", "freeze_reason"):
                        u[field] = row[field]
                if "application_frozen" in patch:
                    manual = bool(patch["application_frozen"])
                    source = "admin_manual" if manual else ("auto_stacks" if u["penalty_stacks"] >= 3 else "")
                    u["application_frozen"] = bool(source)
                    u["freeze_reason"] = str(patch.get("freeze_reason") or "管理员手动冻结") if manual else ("累计违规冻结" if source else "")
                    conn.execute("UPDATE discord_users SET freeze_source=? WHERE discord_id=?", (source, discord_id))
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
                if "is_banned" in patch and not u["is_banned"] and r["is_banned"]:
                    self._unban_locked(conn, discord_id, now)
                self._sync_standing_locked(conn, discord_id, now)
                conn.commit()
            finally:
                conn.close()
        return self.get_discord_user(discord_id)
