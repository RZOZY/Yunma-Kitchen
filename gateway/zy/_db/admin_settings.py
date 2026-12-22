from __future__ import annotations

from typing import Any

from .. import db


class AdminSettingsMixin:
    def admin_state(self) -> dict[str, str]:
        with db.closing(self._connect()) as conn:
            return dict(conn.execute("SELECT key,value FROM system_settings WHERE key GLOB 'admin_*' "
                                     "UNION ALL SELECT 'has_passkey', CAST(EXISTS(SELECT 1 FROM admin_passkeys) AS TEXT)"))

    def is_admin_2fa_active(self) -> bool:
        state = self.admin_state()
        return bool(state.get("admin_totp_secret_enc", "").strip()) or state["has_passkey"] == "1"

    def list_admin_passkeys(self) -> list[dict[str, Any]]:
        with db.closing(self._connect()) as conn:
            rows = conn.execute("SELECT id,name,alg,sign_count,transports_json,created_at,last_used_at,updated_at "
                                "FROM admin_passkeys ORDER BY created_at")
            result = [dict(row) for row in rows]
            for key in result:
                key["transports"] = db.json.loads(key.pop("transports_json"))
            return result

    def get_admin_passkey(self, cred_id: str) -> dict[str, Any] | None:
        with db.closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM admin_passkeys WHERE id=?", (cred_id,)).fetchone()
            return dict(row) if row else None

    def admin_change(self, ver: int, updates: dict[str, str] | None = None, *, bump=False,
                     ticket=None, pre_ticket=None, otp=None, add_key=None, remove_key=None, assertion=None) -> int:
        """Commit a verified operation with its replay guards under the same writer lock."""
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
            state = dict(conn.execute("SELECT key,value FROM system_settings WHERE key GLOB 'admin_*'"))
            if int(state.get("admin_sessions_ver", "1")) != ver:
                raise ValueError("session changed")
            changes = dict(updates or {})
            if ticket or pre_ticket:
                conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (now,))
            for proof in (ticket, pre_ticket):
                if not proof:
                    continue
                if proof["exp"] <= now or not conn.execute(
                    "INSERT OR IGNORE INTO admin_auth_nonces VALUES(?,?,?)",
                    (proof["nonce"], proof["exp"], now)
                ).rowcount:
                    raise ValueError("expired or consumed ticket")
            if otp:
                field, encrypted, step = otp
                previous = int(state.get("admin_totp_last_step", "0"))
                if state.get(field) != encrypted or (field == "admin_totp_secret_enc" and step <= previous):
                    raise ValueError("invalid or reused TOTP")
                changes["admin_totp_last_step"] = str(max(previous, step))
            if add_key:
                if conn.execute("SELECT 1 FROM peer_tombstones WHERE entity_type='admin_passkey' AND entity_key=?",
                                (add_key["id"],)).fetchone() or not conn.execute("""
                    INSERT OR IGNORE INTO admin_passkeys
                    (id,name,public_key_b64,alg,sign_count,transports_json,created_at,updated_at)
                    VALUES(:id,:name,:public_key_b64,:alg,:sign_count,:transports_json,:now,:now)
                    """, {**add_key, "now": now}).rowcount:
                    raise ValueError("duplicate credential")
            if remove_key:
                if not conn.execute("DELETE FROM admin_passkeys WHERE id=?", (remove_key,)).rowcount:
                    raise ValueError("unknown credential")
                self.peer.tombstone(conn, "admin_passkey", remove_key, now)
            if assertion:
                key, count = assertion
                if not conn.execute("""UPDATE admin_passkeys SET sign_count=MAX(sign_count,?),
                        last_used_at=?,updated_at=? WHERE id=? AND public_key_b64=?
                        AND (sign_count=0 OR sign_count<?)""",
                        (count, now, now, key["id"], key["public_key_b64"], count)).rowcount:
                    raise ValueError("stale credential counter")
            if bump:
                ver += 1
                changes["admin_sessions_ver"] = str(ver)
            conn.executemany("""INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                [(k, v, now) for k, v in changes.items()])
            return ver

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT value FROM system_settings WHERE key = ?", (key,)
                ).fetchone()
                return str(row["value"]) if row is not None else default
            finally:
                conn.close()

    def get_all_settings(self, *, mask_secrets: bool = False) -> dict[str, str]:
        secret_keys = {
            "discord_client_secret",
            "discord_bot_token",
            "mihomo_subscription_url",
            "tunnel_token",
        }
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT key, value FROM system_settings").fetchall()
                out: dict[str, str] = {}
                for r in rows:
                    k = str(r["key"])
                    if mask_secrets and k.startswith("admin_"):
                        continue
                    v = str(r["value"])
                    if mask_secrets and k in secret_keys and v:
                        out[k] = "***" + v[-4:] if len(v) > 6 else "******"
                    else:
                        out[k] = v
                return out
            finally:
                conn.close()

    def set_settings(self, updates: dict[str, Any]) -> dict[str, str]:
        secret_keys = {
            "discord_client_secret",
            "discord_bot_token",
            "mihomo_subscription_url",
            "tunnel_token",
        }
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                for k, v in updates.items():
                    if v is None:
                        continue
                    key_str = str(k)
                    val = str(v)
                    # Community policy: never persist or expose Discord server invite links
                    if key_str == "discord_guild_invite_url":
                        val = ""
                    # Prevent masked placeholder values ("***xxxx" / "******") from overwriting real secrets
                    if key_str in secret_keys and val.startswith("***"):
                        continue
                    conn.execute(
                        """
                        INSERT INTO system_settings (key, value, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                        """,
                        (key_str, val, now),
                    )
                    if key_str == "site_maintenance_closed" and val.strip() in ("1", "true", "True", "yes"):
                        conn.execute(
                            """
                            UPDATE quota_grants
                            SET audit_status='exempt_outage', updated_at=?
                            WHERE audit_status='pending'
                            """,
                            (now,),
                        )
                        conn.execute(
                            """
                            UPDATE lottery_applications
                            SET status='cancelled', note='技术性闭站自动退回免责', updated_at=?
                            WHERE status='pending'
                            """,
                            (now,),
                        )
                conn.commit()
            finally:
                conn.close()
        return self.get_all_settings()

    def is_maintenance_closed(self) -> bool:
        return self.get_setting("site_maintenance_closed", "0").strip() in ("1", "true", "True", "yes")

    def get_maintenance_message(self) -> str:
        msg = self.get_setting("site_maintenance_message", "").strip()
        return msg or "雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！"
