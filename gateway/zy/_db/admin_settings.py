from __future__ import annotations

import base64
import json
import random
from typing import Any

from .. import db
from .schema import DEFAULT_GATE_RULES, DEFAULT_MAINTENANCE_MESSAGE


_WEBP_PREFIX = "data:image/webp;base64,"
_MAX_WEBP_BYTES = 65536


def _validate_webp(value: str) -> None:
    if not value.startswith(_WEBP_PREFIX):
        raise ValueError("公告图片必须使用 WebP 数据链接")
    encoded = value[len(_WEBP_PREFIX):]
    if len(encoded) > ((_MAX_WEBP_BYTES + 2) // 3) * 4:
        raise ValueError("公告图片不能超过 64 KB")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError("公告图片 Base64 编码无效") from exc
    if not (12 <= len(data) <= _MAX_WEBP_BYTES and data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        raise ValueError("公告图片必须为不超过 64 KB 的 WebP")


def normalize_gate_rules(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ValueError("门禁规则必须为有效的 JSON 数组") from exc
    if not isinstance(raw, list) or len(raw) > 6:
        raise ValueError("门禁规则必须为数组且最多 6 条")
    rules = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"icon", "text", "enabled"}:
            raise ValueError("每条门禁规则须包含 icon、text、enabled 三个字段")
        if item["icon"] not in ("shield", "lock", "clock", "spark") or type(item["enabled"]) is not bool:
            raise ValueError("门禁规则图标或启用状态无效")
        text = item["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > 80:
            raise ValueError("每条门禁规则须为 1 至 80 字的文本")
        rules.append({**item, "text": text.strip()})
    return rules


def normalize_announcements(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, list) or len(raw) > 12:
        raise ValueError("公告必须为列表且最多 12 条")
    items = []
    fields = ("id", "text", "mood_type", "mood_value", "image_webp")
    for item in raw:
        if not isinstance(item, dict) or any(not isinstance(item.get(k, ""), str) for k in fields):
            raise ValueError("公告格式无效")
        item_id = item.get("id", "").strip()
        if len(item_id) > 64:
            raise ValueError("公告 ID 最多 64 字")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("公告启用状态必须为布尔值")
        text = item.get("text", "").strip()
        mood = item.get("mood_type", "none").strip()
        value = item.get("mood_value", "").strip()
        image = item.get("image_webp", "").strip()
        if mood not in ("none", "svg", "kaomoji"):
            raise ValueError("公告心情类型无效")
        if len(value) > 64 or "<" in value or ">" in value:
            raise ValueError("公告心情内容无效")
        if len(text) > 500 or not (text or image):
            raise ValueError("公告需包含文字或图片，文字最多 500 字")
        if image:
            _validate_webp(image)
        items.append({
            "id": item_id or db.secrets.token_hex(12), "text": text,
            "mood_type": mood, "mood_value": "" if mood == "none" else value,
            "image_webp": image, "enabled": enabled,
        })
    return items


class AdminSettingsMixin:
    normalize_announcements = staticmethod(normalize_announcements)

    def get_gate_rules(self):
        try:
            return normalize_gate_rules(self.get_setting("gate_rules_json"))
        except ValueError:
            return DEFAULT_GATE_RULES

    def get_announcements(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        try:
            items = normalize_announcements(self.get_setting("site_announcements_json", "[]"))
        except ValueError:
            return []
        return [item for item in items if item["enabled"]] if enabled_only else items

    def pick_active_announcement(
        self, *, enabled_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        if enabled_items is None:
            enabled_items = self.get_announcements(enabled_only=True)
        if enabled_items:
            return random.choice(enabled_items)
        legacy = self.get_setting("site_announcement", "").strip()
        if not legacy:
            return None
        return {"id": "legacy", "text": legacy, "mood_type": "none", "mood_value": "",
                "image_webp": "", "enabled": True}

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
                if db.THRESHOLDS.keys() & updates.keys():
                    conn.execute("BEGIN IMMEDIATE")
                    db.thresholds({**dict(conn.execute("SELECT key,value FROM system_settings")), **updates},
                                  self.pool_min_benchmarks(conn))
                for k, v in updates.items():
                    if v is None:
                        continue
                    key_str = str(k)
                    val = db._json_dumps(normalize_gate_rules(v)) if key_str == "gate_rules_json" else str(v)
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
        return msg or DEFAULT_MAINTENANCE_MESSAGE
