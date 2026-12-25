"""Discord account lifecycle. All *_locked operations share the caller's transaction."""
from __future__ import annotations

from contextlib import closing

from .. import db

WEEK = 7 * 86400


class PermanentBanError(ValueError):
    reason_code = "permanent_banned"

    def __init__(self):
        super().__init__("该 Discord 账号已被永久禁入，无法再次登录。")


def compute_user_state(user):
    if user.get("is_banned"):
        return "banned"
    if any(int(user.get(k) or 0) > 0 for k in ("code_strike_count", "ua_flag_count", "penalty_stacks")):
        return "risk"
    return "normal"


class StandingMixin:
    compute_user_state = staticmethod(compute_user_state)

    def is_admin_discord(self, discord_id):
        did = str(discord_id or "").strip()
        return bool(did and did == self.get_setting("admin_discord_id", "").strip())

    def get_standing(self, did):
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM user_standing_ledger WHERE discord_id=?", (did,)).fetchone()
            return dict(row) if row else {}

    @staticmethod
    def _sync_standing_locked(conn, did, ts):
        conn.execute("""INSERT INTO user_standing_ledger
            (discord_id,username,global_name,penalty_stacks,application_frozen,freeze_reason,updated_at,
             avatar,roles_json,last_violation_at,last_decay_at,freeze_source)
            SELECT discord_id,username,global_name,penalty_stacks,application_frozen,freeze_reason,?,
                   avatar,roles_json,last_violation_at,last_decay_at,freeze_source
            FROM discord_users WHERE discord_id=?
            ON CONFLICT(discord_id) DO UPDATE SET username=excluded.username,
            global_name=excluded.global_name,penalty_stacks=excluded.penalty_stacks,
            application_frozen=excluded.application_frozen,freeze_reason=excluded.freeze_reason,
            avatar=excluded.avatar,roles_json=excluded.roles_json,expired_at=0,
            last_violation_at=excluded.last_violation_at,last_decay_at=excluded.last_decay_at,
            freeze_source=excluded.freeze_source,
            updated_at=excluded.updated_at""", (ts, did))

    @staticmethod
    def _unban_locked(conn, did, ts):
        conn.execute("""UPDATE discord_users SET is_banned=0,ban_reason='',banned_at=0,ban_expires_at=0,
            code_strike_count=0,last_code_strike_at=0,ua_flag_count=0,last_flagged_ua='',last_risk_reason='',
            updated_at=? WHERE discord_id=?""", (ts, did))
        conn.execute("""UPDATE api_keys SET enabled=1,updated_at=? WHERE discord_id=?
                        AND key_value NOT LIKE 'destroyed:%' AND key_value != ''""", (ts, did))
        conn.execute("""UPDATE penalty_appeals SET status='approved',resolved_at=?
            WHERE discord_id=? AND appeal_type='ban' AND status='pending'""", (ts, did))

    def ban_info(self, user, *, now=None):
        ts = db.time.time() if now is None else now
        did = user["discord_id"]
        pending = self.list_penalty_appeals(discord_id=did, status="pending") if user["is_banned"] else []
        return {
            **{k: user[k] for k in ("is_banned", "ban_reason", "banned_at", "ban_expires_at")},
            "remaining_seconds": max(0, int(user["ban_expires_at"] - ts)),
            "ban_count": self.get_standing(did).get("ban_count", 0),
            "active_appeal": next((a for a in pending if a["appeal_type"] == "ban"), None),
        }

    def _delete_member_locked(self, conn, did, ts, *, count_ban=False, reason=""):
        user = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
        if not user or (count_ban and not user["is_banned"]):
            return False
        self._sync_standing_locked(conn, did, ts)
        if reason == "lease_expired":
            conn.execute("UPDATE user_standing_ledger SET expired_at=? WHERE discord_id=?", (ts, did))
        if count_ban:
            conn.execute("""UPDATE user_standing_ledger SET ban_count=ban_count+1,
                permanent_banned=MAX(permanent_banned,ban_count+1>=3),last_ban_reason=?
                WHERE discord_id=?""", (user["ban_reason"], did))
        conn.execute("""UPDATE quota_grants SET status='released',audit_status='exempt_returned',
            returned_quota=MAX(0,granted_quota-used_valid-orphaned_locked_quota),returned_eligible=MAX(0,granted_quota-used_valid-orphaned_locked_quota),
            updated_at=? WHERE discord_id=? AND status='active'""", (ts, did))
        conn.execute("""UPDATE lottery_applications SET status='cancelled',updated_at=?
            WHERE discord_id=? AND status='pending'""", (ts, did))
        conn.execute("""UPDATE penalty_appeals SET status='cancelled',resolved_at=?
            WHERE discord_id=? AND status='pending' AND appeal_type='ban'""", (ts, did))
        for (kid,) in conn.execute("SELECT key_id FROM api_keys WHERE discord_id=?", (did,)):
            self.peer.tombstone(conn, "api_key", kid, ts)
            if reason:
                self._remember_signout(conn, "key:" + kid, reason, ts)
        self.peer.tombstone(conn, "discord_user", did, ts)
        if reason:
            self._remember_signout(conn, did, reason, ts)
        conn.execute("DELETE FROM api_keys WHERE discord_id=?", (did,))
        conn.execute("DELETE FROM discord_users WHERE discord_id=?", (did,))
        return True

    def _remember_signout(self, conn, subject, reason, ts):
        # Keep only the reason and a stable identifier, never the expired key value.
        conn.execute("""INSERT OR REPLACE INTO peer_tombstones
            (entity_type,entity_key,deleted_at,origin_node) VALUES (?,?,?,?)""",
            (reason, subject, ts, self.peer.config.node_id))

    def invalid_key_error(self, api_key):
        reason = self.signout_reason("key:" + db.compute_key_id(api_key))
        if reason in ("lease_expired", "guild_revoked"):
            return reason, "社区资格或七天租约已失效，请重新登录 Discord。"
        return "authentication_error", "无效或已禁用的 API 密钥"

    def signout_reason(self, did):
        with closing(self._connect()) as conn:
            row = conn.execute("""SELECT entity_type FROM peer_tombstones WHERE entity_key=?
                AND entity_type IN ('lease_expired','guild_revoked') ORDER BY deleted_at DESC LIMIT 1""",
                (did,)).fetchone()
            return row[0] if row else "unauthenticated"

    def _reverify_matches_locked(self, conn, user, *, expected_gate_ver, expected_session_ver,
                                 expected_activated_at):
        return (user is not None and not user["is_banned"]
                and user["session_ver"] == expected_session_ver
                and user["activated_at"] == expected_activated_at
                and self._role_gate_locked(conn)["version"] == expected_gate_ver)

    def kick_delete(self, did, *, reason="", now=None, session_ver=None,
                    expected_gate_ver=None, expected_session_ver=None, expected_activated_at=None):
        ts = db.time.time() if now is None else now
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if reason or expected_gate_ver is not None:
                user = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if not user or user["is_banned"] or self.is_admin_discord(did):
                    return False
                if expected_gate_ver is not None and not self._reverify_matches_locked(
                    conn, user, expected_gate_ver=expected_gate_ver, expected_session_ver=expected_session_ver,
                    expected_activated_at=expected_activated_at,
                ):
                    return False
                if session_ver is not None and user["session_ver"] != session_ver:
                    return False
                if reason == "lease_expired" and user["activated_until"] > ts:
                    return False
            changed = self._delete_member_locked(conn, did, ts, reason=reason)
        if changed:
            self.peer.schedule_notify()
        return changed

    def _sweep_members_locked(self, conn, ts):
        conn.execute("""DELETE FROM peer_tombstones WHERE entity_type IN ('lease_expired','guild_revoked')
                        AND deleted_at<?""", (ts - WEEK,))
        expired = conn.execute("""SELECT discord_id,guild_status FROM discord_users
            WHERE is_banned=0 AND discord_id<>? AND (activated_until<=? OR guild_status='revoked')""",
            (self.get_setting("admin_discord_id", "").strip(), ts)).fetchall()
        for did, status in expired:
            reason = "guild_revoked" if status == "revoked" else "lease_expired"
            self._delete_member_locked(conn, did, ts, reason=reason)
        banned = conn.execute("""SELECT discord_id FROM discord_users u
            WHERE is_banned=1 AND ban_expires_at>0 AND ban_expires_at<=?
            AND NOT EXISTS (SELECT 1 FROM penalty_appeals a WHERE a.discord_id=u.discord_id
                            AND a.appeal_type='ban' AND a.status='pending')""", (ts,)).fetchall()
        for (did,) in banned:
            self._delete_member_locked(conn, did, ts, count_ban=True)
        return len(expired) + len(banned)
