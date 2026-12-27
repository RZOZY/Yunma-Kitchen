"""Discord account lifecycle. All *_locked operations share the caller's transaction."""
from __future__ import annotations

import re
from contextlib import closing
from uuid import uuid4

from .. import db
from ..identity import resolve
from .layout_prefs import layout_subject, next_version, save_subject, valid_subject

WEEK = 7 * 86400


class PreBlacklistError(ValueError):
    reason_code = "user_blacklisted"
    message = "该账号已被列入站点禁入名单，拒绝进入站点"

    def __init__(self):
        super().__init__(self.message)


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

    @staticmethod
    def _admin_id_locked(conn):
        row = conn.execute("SELECT value FROM system_settings WHERE key='admin_discord_id'").fetchone()
        return row[0].strip() if row else ""

    def is_pre_blacklisted_locked(self, conn, did, username=""):
        # Existing callers may supply a username, but only the permanent ID authorizes a match.
        if not did or did == self._admin_id_locked(conn):
            return False
        return conn.execute("""SELECT 1 FROM discord_pre_blacklist
            WHERE discord_id=? AND discord_id!=''""", (did,)).fetchone() is not None

    @staticmethod
    def _pre_blacklist_event(conn, uid, action, name, did, detail, ts):
        conn.execute("""INSERT INTO pre_blacklist_events
            (entry_uid,action,username_norm,discord_id,detail,created_at) VALUES (?,?,?,?,?,?)""",
            (uid, action, name, did, detail, ts))

    def _evict_for_pre_blacklist_locked(self, conn, did, ts, *, newly_blocked=False):
        if not did or did == self._admin_id_locked(conn):
            return False
        keys = conn.execute("""SELECT key_id,enabled AND (expires_at IS NULL OR expires_at>?) AS active
            FROM api_keys WHERE discord_id=?""", (ts, did)).fetchall()
        apps = conn.execute("""UPDATE lottery_applications SET status='cancelled',updated_at=?
            WHERE discord_id=? AND status='pending' RETURNING pt_date,window_idx""", (ts, did)).fetchall()
        grants = conn.execute("SELECT * FROM quota_grants WHERE discord_id=? AND status='active'",
                              (did,)).fetchall()
        for kid, _ in keys:
            self.peer.tombstone(conn, "api_key", kid, ts, persist=True)
            self._remember_signout(conn, "key:" + kid, PreBlacklistError.reason_code, ts)
        if keys:
            conn.execute("DELETE FROM api_keys WHERE discord_id=?", (did,))
        for day, idx in apps:
            self.peer.tombstone(conn, "lottery_app", f"{day}:{idx}:{did}", ts, persist=True)
        for grant in grants:
            rem = max(0, self.eff_limit(grant) - grant["used_valid"])
            conn.execute("""UPDATE quota_grants SET status='released',audit_status='exempt_returned',
                returned_quota=returned_quota+?,returned_eligible=returned_eligible+?,updated_at=?
                WHERE id=?""", (rem, rem, ts, grant["id"]))
        if newly_blocked or any(k["active"] for k in keys) or apps or grants:
            changed = conn.execute("""UPDATE discord_users SET session_ver=session_ver+1,updated_at=?
                WHERE discord_id=?""", (ts, did)).rowcount
            return bool(changed or keys or apps or grants)
        return bool(keys)

    def check_and_lock_pre_blacklist(self, did, username=None, *, now=None, authoritative_username: bool = False):
        did = str(did or "").strip()
        if not did:
            return False
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if did == self._admin_id_locked(conn):
                return False
            ts = db.time.time() if now is None else now
            name = (username or "").strip().lower()
            # Only a fresh Discord profile can replace a previously observed handle.
            row = conn.execute("""UPDATE discord_pre_blacklist SET hit_count=hit_count+1,
                last_hit_at=?,updated_at=?,username_norm=CASE
                    WHEN ? OR username_norm='' THEN COALESCE(NULLIF(?,''),username_norm)
                    ELSE username_norm END
                WHERE discord_id=? AND discord_id!='' RETURNING entry_uid,username_norm,reason""",
                (ts, ts, authoritative_username, name, did)).fetchone()
            if not row:
                return False
            self._evict_for_pre_blacklist_locked(conn, did, ts)
            self._pre_blacklist_event(conn, row["entry_uid"], "hit", row["username_norm"], did, row["reason"], ts)
        self.peer.schedule_notify()
        return True

    def _parse_pre_blacklist_target(self, conn, target):
        if re.fullmatch(r"[0-9]{15,22}", target) or re.fullmatch(r"m_[0-9a-f]{12}", target):
            did = resolve(self, target) if target.startswith("m_") else target
            row = conn.execute("""SELECT username FROM discord_users WHERE discord_id=?
                UNION ALL SELECT username FROM user_standing_ledger WHERE discord_id=? LIMIT 1""",
                (did, did)).fetchone()
            if target.startswith("m_") and not row:
                raise ValueError("无法识别 member_ref")
            name = (row[0] or "").strip().lower() if row else ""
        else:
            name = target.removeprefix("@").lower()
            if not re.fullmatch(r"[a-z0-9._]{2,32}", name):
                raise ValueError("请输入有效的 Discord 用户名、member_ref 或纯数字 Discord ID")
            ids = conn.execute("""SELECT discord_id FROM discord_users WHERE lower(username)=?
                UNION SELECT discord_id FROM user_standing_ledger WHERE lower(username)=?""",
                (name, name)).fetchall()
            if not ids:
                raise ValueError("该 @用户名 尚未在本站建档；为防止改名绕过或重名误封，请在 Discord 开启「开发者模式」后右键复制其 17~20 位纯数字用户 ID 录入")
            if len(ids) > 1:
                raise ValueError("用户名匹配多个历史账号，请指定 member_ref 或纯数字 Discord ID")
            did = ids[0][0]
        if did == self._admin_id_locked(conn):
            raise ValueError("不能将当前站点管理员账号加入预设禁入名单")
        if not re.fullmatch(r"[0-9]{15,22}", did or ""):
            raise ValueError("请输入有效的 Discord 数字 ID")
        return did, name

    def add_pre_blacklist_entries(self, raw_targets, reason=""):
        parts = [raw_targets] if isinstance(raw_targets, str) else raw_targets
        if not isinstance(parts, list) or not all(isinstance(p, str) for p in parts) or not isinstance(reason, str):
            raise ValueError("请提供有效的禁入目标和原因")
        targets = list(dict.fromkeys(t for p in parts for t in re.split(r"[\s,，]+", p) if t))
        if not targets:
            raise ValueError("请提供禁入目标")
        added = merged = evicted = 0
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            ts = db.time.time()
            for target in targets:
                did, name = self._parse_pre_blacklist_target(conn, target)
                uid = str(uuid4())
                row = conn.execute("""INSERT INTO discord_pre_blacklist
                    (entry_uid,username_norm,discord_id,reason,locked_at,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(discord_id) WHERE discord_id!='' DO UPDATE SET
                        username_norm=COALESCE(NULLIF(username_norm,''),excluded.username_norm),
                        reason=COALESCE(NULLIF(excluded.reason,''),reason),updated_at=excluded.updated_at
                    RETURNING entry_uid,username_norm,reason""",
                    (uid, name, did, reason.strip(), ts, ts, ts)).fetchone()
                created = row["entry_uid"] == uid
                added += created
                merged += not created
                evicted += self._evict_for_pre_blacklist_locked(conn, did, ts, newly_blocked=created)
                self._pre_blacklist_event(conn, row["entry_uid"], "add" if created else "merge",
                                          row["username_norm"], did, row["reason"], ts)
        self.peer.schedule_notify()
        return dict(added=added, merged=merged, evicted=evicted)

    def list_pre_blacklist(self):
        with closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute("""SELECT b.*,
                COALESCE(NULLIF(u.global_name,''),l.global_name,'') AS global_name
                FROM discord_pre_blacklist b LEFT JOIN discord_users u ON u.discord_id=b.discord_id
                LEFT JOIN user_standing_ledger l ON l.discord_id=b.discord_id
                ORDER BY b.created_at DESC,b.entry_uid""")]

    def _remove_pre_blacklist_locked(self, conn, row, ts, action="remove", detail=""):
        uid = row["entry_uid"]
        conn.execute("DELETE FROM discord_pre_blacklist WHERE entry_uid=?", (uid,))
        self.peer.tombstone(conn, "pre_blacklist", uid, ts, persist=True)
        self._pre_blacklist_event(conn, uid, action, row["username_norm"], row["discord_id"], detail, ts)

    def remove_pre_blacklist_entry(self, entry_uid):
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM discord_pre_blacklist WHERE entry_uid=?", (entry_uid,)).fetchone()
            if not row:
                return False
            self._remove_pre_blacklist_locked(conn, row, db.time.time())
        self.peer.schedule_notify()
        return True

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

    @staticmethod
    def _release_purged_grants_locked(conn, did=None, ts=None):
        # Locally release everything. During a pull preserve activity after each member's purge.
        if did is None:
            source = "SELECT entity_key AS did,deleted_at AS ts FROM peer_tombstones WHERE entity_type='member_purge'"
            grant_cutoff, app_cutoff = "AND created_at<=p.ts", "AND updated_at<=p.ts"
            params = ()
        else:
            source = "SELECT ? AS did,? AS ts"
            grant_cutoff = app_cutoff = ""
            params = (did, ts)
        remaining = "MAX(0,granted_quota-used_valid-orphaned_locked_quota-reclaimed_quota-returned_quota)"
        conn.execute(f"""UPDATE quota_grants SET status='released',audit_status='exempt_returned',
            returned_quota=returned_quota+{remaining},returned_eligible=returned_eligible+{remaining},
            updated_at=p.ts FROM ({source}) p WHERE discord_id=p.did AND status='active' {grant_cutoff}""", params)
        conn.execute(f"""UPDATE lottery_applications SET status='cancelled',updated_at=p.ts
            FROM ({source}) p WHERE discord_id=p.did AND status='pending' {app_cutoff}""", params)

    def purge_member(self, did, *, now=None):
        key = "user:" + did
        if not valid_subject(key, "portal"):
            raise ValueError("彻底删除操作仅接受稳定成员标识")
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if did == self._admin_id_locked(conn):
                raise ValueError("不能彻底删除当前站点管理员账号")
            ts = db.time.time() if now is None else now
            self._release_purged_grants_locked(conn, did, ts)
            for (kid,) in conn.execute("SELECT key_id FROM api_keys WHERE discord_id=?", (did,)):
                self.peer.tombstone(conn, "api_key", kid, ts, persist=True)
            for table in ("api_keys", "discord_users", "user_standing_ledger", "penalty_events", "penalty_appeals"):
                conn.execute(f"DELETE FROM {table} WHERE discord_id=?", (did,))
            self.peer.tombstone(conn, "discord_user", did, ts, persist=True)
            self.peer.tombstone(conn, "member_purge", did, ts, persist=True)
            subject = layout_subject(conn, key, "portal") or {}
            save_subject(conn, key, "portal", next_version(subject.get("subject_gen", 1)), 1, 0,
                         self.peer.config.node_id, max(ts, subject.get("updated_at", 0) + 1e-6))
            conn.execute("DELETE FROM ui_layout_prefs WHERE subject_key=? AND surface='portal'", (key,))
        return True

    def _remember_signout(self, conn, subject, reason, ts):
        # Keep only the reason and a stable identifier, never the expired key value.
        conn.execute("""INSERT OR REPLACE INTO peer_tombstones
            (entity_type,entity_key,deleted_at,origin_node) VALUES (?,?,?,?)""",
            (reason, subject, ts, self.peer.config.node_id))

    def invalid_key_error(self, api_key):
        reason = self.signout_reason("key:" + db.compute_key_id(api_key))
        if reason == PreBlacklistError.reason_code:
            return reason, PreBlacklistError.message
        if reason in ("lease_expired", "guild_revoked"):
            return reason, "社区资格或七天租约已失效，请重新登录 Discord。"
        return "authentication_error", "无效或已禁用的 API 密钥"

    def signout_reason(self, did):
        with closing(self._connect()) as conn:
            row = conn.execute("""SELECT entity_type FROM peer_tombstones WHERE entity_key=?
                AND entity_type IN ('lease_expired','guild_revoked','user_blacklisted') ORDER BY deleted_at DESC LIMIT 1""",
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
