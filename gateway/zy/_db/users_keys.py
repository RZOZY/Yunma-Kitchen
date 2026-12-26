from __future__ import annotations

import sqlite3
from typing import Any

from .. import db
from ..identity import identity, matches
from ..ua_security import UAVerdict
from .standing import PermanentBanError, PreBlacklistError, StandingMixin, WEEK


DESTROYED_KEY_PREVIEW = "已销毁（空窗保护中）"


class RoleGateConflict(ValueError):
    """The administrator edited an older revision of the role gate."""


def is_destroyed_key_value(val: str | None) -> bool:
    return not (val or "").strip() or str(val).startswith("destroyed:")


class CountsDict(dict):
    def __eq__(self, other):
        if isinstance(other, dict) and set(other.keys()) == {"all", "normal", "risk", "banned"}:
            return {k: self.get(k, 0) for k in ("all", "normal", "risk", "banned")} == other
        return super().__eq__(other)


class UsersKeysMixin(StandingMixin):
    # ------------------------------------------------------------------ Discord Users & Keys

    @staticmethod
    def normalize_primary_roles(roles):
        if not isinstance(roles, list):
            raise ValueError("roles 必须为数组")
        out = []
        seen = set()
        for item in roles:
            if not isinstance(item, dict) or set(item) != {"role_id", "name", "priority", "access"}:
                raise ValueError("每项须包含 role_id、name、priority、access 四个字段")
            rid, name = item["role_id"], item["name"]
            if not isinstance(rid, str) or not db.re.fullmatch(r"[1-9][0-9]{0,19}", rid.strip()):
                raise ValueError("role_id 必须是正整数形式的 Discord ID 字符串")
            rid = rid.strip()
            if rid in seen or int(rid) >= 2**64:
                raise ValueError("身份组 ID 重复或超出范围")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("身份组名称不能为空")
            if type(item["priority"]) is not int or item["access"] not in ("ranked", "whitelist", "cosmetic", "blocked"):
                raise ValueError("priority 必须是整数，access 必须为 ranked、whitelist、cosmetic 或 blocked")
            out.append(dict(item, role_id=rid, name=name.strip()))
            seen.add(rid)
        return sorted(out, key=lambda r: r["priority"])

    @staticmethod
    def _role_gate_locked(conn):
        raw = conn.execute("SELECT value FROM system_settings WHERE key='discord_role_gate_json'").fetchone()
        gate = db.json.loads(raw[0])
        gate.setdefault("require_gate", False)
        gate.setdefault("pre_ranked_access", {})
        return gate

    def role_gate(self):
        with self._lock, db.closing(self._connect()) as conn:
            return self._role_gate_locked(conn)

    def primary_roles(self):
        return self.role_gate()["roles"]

    @staticmethod
    def evaluate_role_gate(roles, gate):
        """Return a rejection code or an empty string. A veto always wins."""
        ids = set(map(str, roles))
        threshold = gate["min_ranked_priority"]
        required = gate.get("require_gate", False) or threshold is not None
        admitted = False
        for role in gate["roles"]:
            access = role["access"]
            if access == "whitelist":
                required = True
            if role["role_id"] not in ids:
                continue
            if access == "blocked":
                return "role_blocked"
            if access == "whitelist" or (
                access == "ranked" and threshold is not None and role["priority"] <= threshold
            ):
                admitted = True
        return "role_required" if required and not admitted else ""

    @staticmethod
    def _gate_members_locked(conn):
        return conn.execute("""SELECT discord_id,session_ver,activated_at,roles_json,
                (oauth_access_token_enc != '' OR oauth_refresh_token_enc != '') AS has_token
            FROM discord_users WHERE is_banned=0 AND guild_status='active' AND activated_until>?
            AND discord_id<>COALESCE((SELECT TRIM(value) FROM system_settings WHERE key='admin_discord_id'),'')""",
                            (db.time.time(),)).fetchall()

    @staticmethod
    def _updated_role_gate(current, changes):
        gate = current.copy()
        for key in ("roles", "min_ranked_priority", "require_gate"):
            if key in changes:
                gate[key] = changes[key]
        was_ranked = current["min_ranked_priority"] is not None
        previous = {r["role_id"]: r["access"] for r in current["roles"]}
        snapshot = dict(current["pre_ranked_access"])
        if gate["min_ranked_priority"] is not None:
            if not was_ranked or not snapshot:
                snapshot = {rid: "whitelist" if access == "whitelist" else "cosmetic"
                            for rid, access in previous.items() if access != "blocked"}
            for role in gate["roles"]:
                if role["access"] != "blocked":
                    snapshot.setdefault(role["role_id"], "cosmetic")
            gate["pre_ranked_access"] = snapshot
        elif was_ranked:
            restored = []
            for role in gate["roles"]:
                rid = role["role_id"]
                if role["access"] == "blocked" or previous.get(rid) == "blocked":
                    access = "blocked"
                else:
                    # Older ranked configurations may predate snapshots.
                    fallback = "whitelist" if role["access"] == "whitelist" else "cosmetic"
                    access = snapshot.get(rid, fallback)
                restored.append({**role, "access": access})
            gate.update(roles=restored, pre_ranked_access={})
        return gate

    def preview_role_gate(self, changes):
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            gate = self._updated_role_gate(self._role_gate_locked(conn), changes)
            members = self._gate_members_locked(conn)
        return dict(total_active_users=len(members),
                    local_non_compliant_count=sum(bool(self.evaluate_role_gate(
                        db._json_loads(row["roles_json"], []), gate)) for row in members),
                    missing_oauth_token_count=sum(not row["has_token"] for row in members))

    def save_role_gate(self, changes, *, evict=False):
        # Serialize version increments and capture sessions before releasing the writer.
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self._role_gate_locked(conn)
            if "expected_version" in changes:
                if type(changes["expected_version"]) is not int:
                    raise ValueError("expected_version 必须为整数")
                if changes["expected_version"] != current["version"]:
                    raise RoleGateConflict("版本冲突，请刷新后重试")
            gate = self._updated_role_gate(current, changes)
            if (current["min_ranked_priority"] is not None and gate["min_ranked_priority"] is None
                    and changes.get("allow_open_gate") is not True
                    and not any(r["access"] == "whitelist" for r in gate["roles"])):
                raise ValueError("关闭准入线将导致门禁完全开放，请勾选确认或保留至少一个白名单身份组")
            gate["version"] = current["version"] + 1
            conn.execute("""UPDATE system_settings SET value=?,updated_at=?
                WHERE key='discord_role_gate_json'""", (db._json_dumps(gate), db.time.time()))
            members = self._gate_members_locked(conn) if evict else []
        self.peer.schedule_notify()
        return gate, members

    @staticmethod
    def resolve_primary_role(roles, definitions):
        ids = set(roles)
        for role in definitions:
            if role["role_id"] in ids:
                return {"role_id": role["role_id"], "name": role["name"]}
        return None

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

    def _row_to_key(self, r: sqlite3.Row) -> dict[str, Any]:
        destroyed = is_destroyed_key_value(r["key_value"])
        return {
            "id": int(r["id"]),
            "destroyed": destroyed,
            "key_value": "" if destroyed else r["key_value"],
            "key_preview": DESTROYED_KEY_PREVIEW if destroyed else db.mask_api_key(r["key_value"]),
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
        display = identity(dict(discord_id=did, global_name=global_name, username=username))["display_name"]
        cycle_days = self.get_activation_cycle_days()
        aad = f"discord:{did}"
        acc_enc = db.encrypt_secret(access_token, aad=aad) if access_token else ""
        ref_enc = db.encrypt_secret(refresh_token, aad=aad) if refresh_token else ""

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self.is_pre_blacklisted_locked(conn, did, username):
                    raise PreBlacklistError()
                ledger = conn.execute("SELECT * FROM user_standing_ledger WHERE discord_id=?", (did,)).fetchone()
                standing = dict(ledger) if ledger else {}
                if standing.get("permanent_banned") or standing.get("ban_count", 0) >= 3:
                    raise PermanentBanError()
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
                if existing_user is None:
                    if not activate_lease:
                        raise ValueError("请重新登录。")
                    # A deleted account's signed cookies must never match its next session.
                    session_ver = db.secrets.randbits(52) + 2 if standing else 1
                    tier_id = resolved_tier_id or "default"
                    act_at = now if activate_lease else 0.0
                    act_until = (now + WEEK) if activate_lease else 0.0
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
                        now + WEEK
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
                raise PreBlacklistError()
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
                (value, kid, now, is_destroyed_key_value(value), did, row["id"]),
            )
            self.peer.rotate(conn, row["key_id"], kid, now)
            updated = conn.execute("SELECT * FROM api_keys WHERE id=?", (row["id"],)).fetchone()
            return self._row_to_key(updated)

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

    def keys_overview(self, state="all", role_id="", q="", ticket_filter="all", debuff_filter="all",
                      page=1, page_size=100):
        page, page_size = max(1, page), min(500, max(1, page_size))

        gate = self.role_gate()
        roles = gate["roles"]
        q, role_id = q.strip().casefold(), role_id.strip()
        counts = CountsDict(all=0, normal=0, risk=0, banned=0, frozen=0, expired=0)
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
            won = {r[0] for r in conn.execute("""SELECT discord_id FROM quota_grants WHERE pt_date=?
                    AND window_idx>0 UNION SELECT discord_id FROM lottery_applications WHERE pt_date=? AND status='won'""",
                    (db.pt_date_key(), db.pt_date_key()))}
        for row in rows:
            u = dict(row)
            did = u["discord_id"]
            u.update(identity(u, admin=True))
            assigned = db._json_loads(u.pop("roles_json"), [])
            primary = self.resolve_primary_role(assigned, roles)
            if role_id and role_id not in map(str, assigned):
                continue
            if not matches(u, q):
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
            destroyed = is_destroyed_key_value(raw_kv)
            u.update(primary_role=primary,
                     key_preview=DESTROYED_KEY_PREVIEW if destroyed else db.mask_api_key(raw_kv),
                     is_banned=bool(u["is_banned"]), key_destroyed=destroyed,
                     key_enabled=not destroyed and bool(u["key_enabled"]),
                     save_payload=bool(u["save_payload"]), active_grant=active)
            users.append(u)
        counts["total_all"] = counts["all"]
        items = users[(page-1)*page_size:page*page_size]
        return dict(buckets=self.list_buckets(), primary_roles=roles, counts=counts, discord_users=items,
                    min_ranked_priority=gate["min_ranked_priority"],
                    items=items, pagination=dict(page=page, page_size=page_size, filtered_total=len(users)))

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
                                     (now, now + WEEK, discord_id))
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
                if r is None or is_destroyed_key_value(r["key_value"]):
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
        return UAVerdict(allowed=not risk["blocked"], flagged=risk["blocked"],
                         matched_rule=risk.get("risk_reason", ""),
                         normalized_ua=risk["normalized_ua"], mode="denylist")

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
                        ban_reason=? WHERE discord_id=?""", (ts, ts + WEEK, ban_reason, did))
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
