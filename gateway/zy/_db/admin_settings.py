from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import random
import re
from typing import Any

from .. import db
from .schema import DEFAULT_GATE_RULES, DEFAULT_MAINTENANCE_MESSAGE


QUOTA_LOCK_MESSAGE = "并发与模型配额已由系统硬表托管，无需手工修改"


class QuotaSettingsLocked(PermissionError):
    status_code = 403


_WEBP_PREFIX = "data:image/webp;base64,"
_MAX_WEBP_BYTES = 65536
ADMIN_SESSION_LEASE_SECONDS = 7 * 86400
ADMIN_IDLE_LOCK_SECONDS = ADMIN_SESSION_LEASE_SECONDS
ADMIN_TRUSTED_LEASE_SECONDS = 30 * 86400
PORTAL_SOURCES = ("portal_totp", "portal_passkey", "portal_refresh")


def lease_seconds(trusted):
    return ADMIN_TRUSTED_LEASE_SECONDS if trusted else ADMIN_SESSION_LEASE_SECONDS


def summarize_user_agent(ua: str) -> str:
    text = (ua or "").lower()
    if "macintosh" in text and "mobile/" in text:
        text = "ipad " + text
    platforms = (("iPad", ("ipad",)),
                 ("iPhone", ("iphone", "ipod")), ("Android", ("android",)),
                 ("Windows PC", ("windows",)), ("Mac", ("macintosh", "mac os x")), ("Linux", ("linux",)))
    browsers = (("Edge", ("edg/", "edge/", "edga/", "edgios/")),
                ("Firefox", ("firefox/", "fxios/")), ("Chrome", ("chrome/", "crios/")),
                ("Safari", ("safari/",)))

    def match(groups):
        return next((name for name, markers in groups if any(m in text for m in markers)), "")
    return " · ".join(filter(None, (match(platforms), match(browsers))))[:64]


def mask_client_ip(ip: str) -> str:
    try:
        addr = ipaddress.ip_address((ip or "").strip().split("%", 1)[0])
    except ValueError:
        return ""
    if addr.version == 4:
        return str(addr).rsplit(".", 1)[0] + ".*"
    return ":".join(f"{int(group, 16):x}" for group in addr.exploded.split(":")[:3]) + "::*"


def device_id(browser_bind_hash: str) -> str:
    return hashlib.sha256(f"admin_dev:{browser_bind_hash}".encode()).hexdigest()[:16]


# Apply the account boundary on the admin host too (e.g. a redeemed portal bridge).
_ACTIVE_LEASE = """revoked_at=0 AND expires_at>? AND write_epoch=?
    AND admin_ver=CAST((SELECT value FROM system_settings WHERE key='admin_sessions_ver') AS INTEGER)
    AND (discord_id='' OR (COALESCE((SELECT trim(value) FROM system_settings WHERE key='admin_discord_id'), '') IN ('', discord_id)
        AND EXISTS (SELECT 1 FROM discord_users u WHERE u.discord_id=admin_unlock_leases.discord_id
                    AND u.is_banned=0 AND u.session_ver=portal_session_ver)))"""


class AdminLocked(ValueError):
    """The caller's lease ceased to authorize this write."""


class Last2FAProtected(ValueError):
    code = "last_2fa_protected"
    message = "不可移除最后一种二步验证方式，请先添加备用验证方式后再移除。"

    def __init__(self):
        super().__init__(self.message)


def _passkey_metadata(key, ticket):
    ticket = ticket or {}
    rp_id = ticket.get("rp_id") or key.get("rp_id", "")
    if key.get("rp_id") and key["rp_id"] != rp_id:
        raise ValueError("credential RP mismatch")
    attachment = key.get("attachment") or ticket.get("attachment", "")
    # Older registration options also offered "any" and "platform_compat".
    if attachment not in ("platform", "cross-platform"):
        attachment = ""
    return rp_id, attachment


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

    @staticmethod
    def _admin_state_locked(conn):
        return dict(conn.execute("SELECT key,value FROM system_settings WHERE key GLOB 'admin_*' "
                                 "UNION ALL SELECT 'has_passkey', CAST(EXISTS(SELECT 1 FROM admin_passkeys) AS TEXT)"))

    def admin_state(self) -> dict[str, str]:
        with db.closing(self._connect()) as conn:
            return self._admin_state_locked(conn)

    def is_admin_2fa_active(self) -> bool:
        state = self.admin_state()
        return bool(state.get("admin_totp_secret_enc", "").strip()) or state["has_passkey"] == "1"

    def list_admin_passkeys(self) -> list[dict[str, Any]]:
        with db.closing(self._connect()) as conn:
            rows = conn.execute("SELECT id,name,alg,sign_count,transports_json,rp_id,attachment,"
                                "created_at,last_used_at,updated_at "
                                "FROM admin_passkeys ORDER BY created_at")
            result = [dict(row) for row in rows]
            for key in result:
                key["transports"] = db.json.loads(key.pop("transports_json"))
            return result

    def get_admin_passkey(self, cred_id: str) -> dict[str, Any] | None:
        with db.closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM admin_passkeys WHERE id=?", (cred_id,)).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _consume_nonce_locked(conn, nonce, exp, now):
        if exp <= now or not conn.execute(
            "INSERT OR IGNORE INTO admin_auth_nonces VALUES(?,?,?)", (nonce, exp, now)
        ).rowcount:
            raise ValueError("expired or consumed ticket")

    def redeem_ssh_sso(self, *, nonce: str, saved_exp: float, browser_bind_hash: str, device_label="", ip_masked="") -> dict:
        """Claim the SSH ticket and create its browser-bound lease in one authority transaction."""
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
            if not nonce.startswith("ssh_sso:") or not db.math.isfinite(saved_exp) or saved_exp <= now:
                raise ValueError("invalid SSH ticket")
            conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (now,))
            self._consume_nonce_locked(conn, nonce, max(now + 600, saved_exp + 300), now)
            ver = int(self._admin_state_locked(conn)["admin_sessions_ver"])
            return self._insert_lease_locked(conn, now, ver, "", 0, browser_bind_hash, "ssh_sso",
                                             device_label=device_label, ip_masked=ip_masked)

    def admin_change(self, ver: int, updates: dict[str, str] | None = None, *, bump=False,
                     ticket=None, pre_ticket=None, otp=None, add_key=None, remove_key=None, assertion=None,
                     portal_refresh=None, usable_rp_ids=None, caller=None, standalone_refresh=False) -> int | dict:
        """Commit a verified operation with its replay guards under the same writer lock."""
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
            if standalone_refresh and caller is None:
                raise AdminLocked()
            if caller is not None:
                origin = self._active_lease_locked(conn, now, caller["lease_id"], caller["admin_ver"],
                                                   caller["write_epoch"])
                if (not origin or origin["admin_ver"] != ver or portal_refresh is not None
                        or origin["browser_bind_hash"] != caller["browser_bind_hash"]):
                    raise AdminLocked()
            state = dict(conn.execute("SELECT key,value FROM system_settings WHERE key GLOB 'admin_*'"))
            if int(state.get("admin_sessions_ver", "1")) != ver:
                raise ValueError("session changed")
            if portal_refresh is not None:
                current = self._verify_portal_locked(conn, now, admin_ver=ver, **portal_refresh)
                if not current:
                    raise ValueError("portal session changed")
            changes = dict(updates or {})
            if "admin_sessions_ver" in changes:
                raise ValueError("use bump to invalidate sessions")
            had_totp = bool(state.get("admin_totp_secret_enc", "").strip())
            has_totp = bool(changes.get("admin_totp_secret_enc", state.get("admin_totp_secret_enc", "")).strip())
            disabling_totp = had_totp and not has_totp
            remove_is_usable = True
            if remove_key and usable_rp_ids is not None:
                row = conn.execute("SELECT rp_id FROM admin_passkeys WHERE id=?", (remove_key,)).fetchone()
                remove_is_usable = bool(row and row["rp_id"] in usable_rp_ids)
            protect_last = disabling_totp or (remove_key and (
                remove_is_usable if usable_rp_ids is not None else conn.execute(
                    "SELECT 1 FROM admin_passkeys LIMIT 1"
                ).fetchone() is not None))
            invalidate = bump or disabling_totp or bool(remove_key) or any(
                k in changes and changes[k] != state.get(k, "")
                for k in ("admin_password_hash", "admin_discord_id")
            )
            if ticket or pre_ticket:
                conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (now,))
            for proof in (ticket, pre_ticket):
                if proof:
                    self._consume_nonce_locked(conn, proof["nonce"], proof["exp"], now)
            if otp:
                field, encrypted, step = otp
                previous = int(state.get("admin_totp_last_step", "0"))
                if state.get(field) != encrypted or (field == "admin_totp_secret_enc" and step <= previous):
                    raise ValueError("invalid or reused TOTP")
                changes["admin_totp_last_step"] = str(max(previous, step))
            if add_key:
                rp_id, attachment = _passkey_metadata(add_key, ticket)
                if conn.execute("SELECT 1 FROM peer_tombstones WHERE entity_type='admin_passkey' AND entity_key=?",
                                (add_key["id"],)).fetchone() or not conn.execute("""
                    INSERT OR IGNORE INTO admin_passkeys
                    (id,name,public_key_b64,alg,sign_count,transports_json,rp_id,attachment,created_at,updated_at)
                    VALUES(:id,:name,:public_key_b64,:alg,:sign_count,:transports_json,:rp_id,:attachment,:now,:now)
                    """, {**add_key, "rp_id": rp_id, "attachment": attachment, "now": now}).rowcount:
                    raise ValueError("duplicate credential")
            if remove_key:
                if not conn.execute("DELETE FROM admin_passkeys WHERE id=?", (remove_key,)).rowcount:
                    raise ValueError("unknown credential")
                self.peer.tombstone(conn, "admin_passkey", remove_key, now)
            if protect_last and not has_totp:
                if usable_rp_ids is None:
                    remaining = conn.execute("SELECT 1 FROM admin_passkeys LIMIT 1").fetchone()
                elif usable_rp_ids:
                    marks = ",".join("?" for _ in usable_rp_ids)
                    remaining = conn.execute(
                        f"SELECT 1 FROM admin_passkeys WHERE rp_id IN ({marks}) LIMIT 1", usable_rp_ids
                    ).fetchone()
                else:
                    remaining = None
                if not remaining:
                    raise Last2FAProtected()
            if assertion:
                key, count = assertion
                rp_id, attachment = _passkey_metadata(key, ticket)
                if not conn.execute("""UPDATE admin_passkeys SET sign_count=MAX(sign_count,?),
                        rp_id=CASE WHEN rp_id='' THEN ? ELSE rp_id END,
                        attachment=CASE WHEN attachment='' THEN ? ELSE attachment END,
                        last_used_at=?,updated_at=? WHERE id=? AND public_key_b64=?
                        AND (rp_id='' OR rp_id=?) AND (attachment='' OR attachment=? OR ?='')
                        AND (sign_count=0 OR sign_count<?)""",
                        (count, rp_id, attachment, now, now, key["id"], key["public_key_b64"],
                         rp_id, attachment, attachment, count)).rowcount:
                    raise ValueError("stale credential counter")
            if invalidate:
                ver += 1
                changes["admin_sessions_ver"] = str(ver)
                conn.execute("""UPDATE admin_unlock_leases SET revoked_at=?, revoked_reason='admin_change',
                    updated_at=? WHERE admin_ver<? AND revoked_at=0 AND expires_at>?""", (now, now, ver, now))
            conn.executemany("""INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                [(k, v, now) for k, v in changes.items()])
            if standalone_refresh:
                # Even a change without a version bump must retire its predecessor.
                conn.execute("""UPDATE admin_unlock_leases SET revoked_at=?,revoked_reason='admin_change',
                             updated_at=? WHERE lease_id=? AND revoked_at=0""", (now, now, origin["lease_id"]))
                # A redeemed bridge still belongs to the portal account after a host change.
                did = origin["discord_id"]
                sv = origin["portal_session_ver"] if did else 0
                if did and not conn.execute("""
                        SELECT 1 FROM discord_users u JOIN system_settings s ON trim(s.value)=u.discord_id
                        WHERE s.key='admin_discord_id' AND u.discord_id=? AND u.is_banned=0 AND u.session_ver=?
                        """, (did, sv)).fetchone():
                    return {"ver": ver, "lease": None}
                lease = self._insert_lease_locked(conn, now, ver, did, sv, origin["browser_bind_hash"],
                                                  "portal_refresh" if did else "refresh",
                                                  trusted=origin["trusted"], device_label=origin["device_label"],
                                                  ip_masked=origin["ip_masked"])
                return {"ver": ver, "lease": lease}
            if portal_refresh is None:
                return ver

            # The old lease was checked before the bump. Re-read the new identity
            # in this transaction so an unbind commits without creating a session.
            identity = {k: portal_refresh[k] for k in ("did", "sv", "browser_bind_hash", "portal_tok_hash")}
            lease = None
            if self._portal_state_locked(conn, now, ver, **identity):
                conn.execute("""UPDATE admin_unlock_leases SET revoked_at=?,revoked_reason='portal_refresh',
                             updated_at=? WHERE lease_id=? AND revoked_at=0""",
                             (now, now, portal_refresh["lease_id"]))
                lease = self._insert_lease_locked(conn, now, ver, identity["did"], identity["sv"],
                                                  identity["browser_bind_hash"], "portal_refresh",
                                                  trusted=current["lease"]["trusted"],
                                                  device_label=current["lease"]["device_label"],
                                                  ip_masked=current["lease"]["ip_masked"])
            return {"ver": ver, "lease": lease}

    def _insert_lease_locked(self, conn, now, admin_ver, discord_id, portal_session_ver,
                             browser_bind_hash, source, ttl=None, trusted=0, device_label="", ip_masked=""):
        if ttl is None:
            ttl = lease_seconds(trusted)
        if not 0 < ttl <= ADMIN_TRUSTED_LEASE_SECONDS or trusted not in (0, 1):
            raise ValueError("invalid lease lifetime or trust")
        self._prune_admin_unlock_leases_locked(conn, now)
        row = conn.execute("""INSERT INTO admin_unlock_leases
            (lease_id,admin_ver,write_epoch,discord_id,portal_session_ver,browser_bind_hash,
             source,created_at,last_active_at,expires_at,origin_node,updated_at,trusted,device_label,ip_masked)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
            (db.secrets.token_urlsafe(32), admin_ver, self.peer.current_write_epoch, discord_id,
             portal_session_ver, browser_bind_hash, source, now, now, now + ttl,
             self.peer.config.node_id, now, int(trusted), device_label, ip_masked)).fetchone()
        return dict(row)

    def create_admin_unlock_lease(self, admin_ver: int, *, discord_id="", portal_session_ver=0,
                                  browser_bind_hash="", source="", ttl=None, trusted=0,
                                  device_label="", ip_masked="") -> dict:
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if admin_ver != int(conn.execute(
                "SELECT value FROM system_settings WHERE key='admin_sessions_ver'"
            ).fetchone()[0]):
                raise ValueError("session changed")
            return self._insert_lease_locked(conn, db.time.time(), admin_ver, discord_id,
                                             portal_session_ver, browser_bind_hash, source, ttl,
                                             trusted, device_label, ip_masked)

    def _portal_state_locked(self, conn, now, admin_ver, did, sv, browser_bind_hash, portal_tok_hash):
        state = self._admin_state_locked(conn)
        if (not did or did != state.get("admin_discord_id", "").strip() or type(sv) is not int or sv < 1
                or not browser_bind_hash or not portal_tok_hash or int(state["admin_sessions_ver"]) != admin_ver
                or not (state.get("admin_totp_secret_enc", "").strip() or state["has_passkey"] == "1")):
            return None
        user = conn.execute("SELECT is_banned,session_ver FROM discord_users WHERE discord_id=?", (did,)).fetchone()
        if not user or user["is_banned"] or int(user["session_ver"]) != sv:
            return None
        if conn.execute("SELECT 1 FROM admin_auth_nonces WHERE nonce=? AND expires_at>?",
                        ("logout_fence:" + portal_tok_hash, now)).fetchone():
            return None
        return state

    def create_portal_admin_lease(self, *, admin_ver, did, sv, browser_bind_hash, portal_tok_hash, source,
                                  trusted=0, ttl=None, device_label="", ip_masked=""):
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
            if source not in ("portal_totp", "portal_passkey") or not self._portal_state_locked(
                    conn, now, admin_ver, did, sv, browser_bind_hash, portal_tok_hash):
                return None
            return self._insert_lease_locked(conn, now, admin_ver, did, sv, browser_bind_hash, source,
                                             ttl, trusted, device_label, ip_masked)

    def _verify_portal_locked(self, conn, now, *, did, sv, browser_bind_hash, portal_tok_hash,
                              admin_ver=None, lease_id="", write_epoch=0, touch=False,
                              allow_trusted_browser=False, device_label="", ip_masked=""):
        if allow_trusted_browser:
            # A stale cookie can identify an old lease, never select the authority's version.
            current_ver = int(conn.execute(
                "SELECT value FROM system_settings WHERE key='admin_sessions_ver'"
            ).fetchone()[0])
            if admin_ver != current_ver:
                lease_id, admin_ver = "", current_ver
        state = self._portal_state_locked(conn, now, admin_ver, did, sv, browser_bind_hash, portal_tok_hash)
        if not state:
            return None
        lease = None
        if lease_id:
            lease = self._active_lease_locked(conn, now, lease_id, admin_ver, write_epoch, allow_promoted=True)
        if (not lease or lease["source"] not in PORTAL_SOURCES or lease["discord_id"] != did
                or lease["portal_session_ver"] != sv or lease["browser_bind_hash"] != browser_bind_hash):
            if not allow_trusted_browser:
                return None
            row = conn.execute("""SELECT * FROM admin_unlock_leases WHERE browser_bind_hash=?
                AND discord_id=? AND portal_session_ver=? AND trusted=1 AND admin_ver=? AND write_epoch=?
                AND revoked_at=0 AND expires_at>? ORDER BY expires_at DESC LIMIT 1""",
                (browser_bind_hash, did, sv, admin_ver, self.peer.current_write_epoch, now)).fetchone()
            if not row or row["source"] not in PORTAL_SOURCES:
                return None
            lease = dict(row)
        if touch:
            lease = self._active_lease_locked(conn, now, lease["lease_id"], admin_ver, lease["write_epoch"],
                                              touch=True, device_label=device_label, ip_masked=ip_masked)
        return {"lease": lease, "state": state}

    def verify_portal_admin(self, **fields):
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if fields.get("touch") else "BEGIN")
            return self._verify_portal_locked(conn, db.time.time(), **fields)

    def get_admin_unlock_lease(self, lease_id: str) -> dict | None:
        with db.closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM admin_unlock_leases WHERE lease_id=?", (lease_id,)).fetchone()
            return dict(row) if row else None

    def verify_admin_unlock_lease(self, lease_id: str, admin_ver: int, write_epoch: int, *,
                                  allow_promoted: bool = False) -> dict | None:
        return self._active_admin_lease(lease_id, admin_ver, write_epoch, allow_promoted=allow_promoted)

    def touch_admin_unlock_lease(self, lease_id: str, admin_ver: int, write_epoch: int, *,
                                 ttl=None, allow_promoted=False, device_label="", ip_masked="") -> dict | None:
        if ttl is not None and not 0 < ttl <= ADMIN_TRUSTED_LEASE_SECONDS:
            raise ValueError("invalid lease lifetime")
        return self._active_admin_lease(lease_id, admin_ver, write_epoch, touch=True, ttl=ttl,
                                        allow_promoted=allow_promoted, device_label=device_label, ip_masked=ip_masked)

    def _active_admin_lease(self, lease_id, admin_ver, write_epoch, **options):
        with self._lock, db.closing(self._connect()) as conn, conn:
            if options.get("touch"):
                conn.execute("BEGIN IMMEDIATE")
            return self._active_lease_locked(conn, db.time.time(), lease_id, admin_ver, write_epoch, **options)

    def _active_lease_locked(self, conn, now, lease_id, admin_ver, write_epoch, *, allow_promoted=False,
                             touch=False, ttl=None, device_label="", ip_masked=""):
        epoch = self.peer.current_write_epoch
        if write_epoch != epoch and not (allow_promoted and 0 <= write_epoch < epoch):
            return None
        active = "WHERE lease_id=? AND admin_ver=? AND " + _ACTIVE_LEASE
        args = (lease_id, admin_ver, now, epoch)
        if not touch:
            row = conn.execute("SELECT * FROM admin_unlock_leases " + active, args).fetchone()
        else:
            row = conn.execute("""UPDATE admin_unlock_leases SET last_active_at=?,updated_at=?,
                expires_at=? + COALESCE(?, CASE WHEN trusted=1 THEN ? ELSE ? END),
                device_label=COALESCE(NULLIF(?,''),device_label),ip_masked=COALESCE(NULLIF(?,''),ip_masked) """
                + active + " RETURNING *", (now, now, now, ttl, ADMIN_TRUSTED_LEASE_SECONDS,
                                             ADMIN_SESSION_LEASE_SECONDS, device_label, ip_masked, *args)).fetchone()
        return dict(row) if row else None

    def _devices_locked(self, conn, now, current_browser_hash):
        rows = conn.execute("SELECT * FROM admin_unlock_leases WHERE " + _ACTIVE_LEASE
                            + " ORDER BY last_active_at DESC, created_at DESC, lease_id",
                            (now, self.peer.current_write_epoch))
        devices = {}
        for row in rows:
            binding = row["browser_bind_hash"]
            item = devices.setdefault(binding, dict(
                device_id=device_id(binding), is_current=binding == current_browser_hash,
                device_label="", ip_masked="", trusted=False, source=row["source"],
                created_at=row["created_at"], last_active_at=row["last_active_at"], expires_at=row["expires_at"]))
            item["trusted"] |= bool(row["trusted"])
            item["created_at"] = min(item["created_at"], row["created_at"])
            item["expires_at"] = max(item["expires_at"], row["expires_at"])
            for field in ("device_label", "ip_masked"):
                item[field] = item[field] or row[field]
        for item in devices.values():
            item["device_label"] = item["device_label"] or "已授权设备"
            item["ip_masked"] = item["ip_masked"] or "--"
        return sorted(devices.values(), key=lambda d: (not d["is_current"], -d["last_active_at"]))

    def list_active_admin_devices(self, current_browser_hash: str):
        with self._lock, db.closing(self._connect()) as conn:
            return self._devices_locked(conn, db.time.time(), current_browser_hash)

    def revoke_admin_devices(self, mode, current_browser_hash, target_device_id="", *, caller=None):
        if mode not in ("single", "others", "all") or not current_browser_hash:
            raise ValueError("invalid revoke mode or browser")
        if mode == "single" and (not isinstance(target_device_id, str)
                                 or not re.fullmatch("[a-fA-F0-9]{16}", target_device_id)):
            raise ValueError("invalid device id")
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
            if caller is not None:
                lease = self._active_lease_locked(conn, now, **caller)
                if not lease or lease["browser_bind_hash"] != current_browser_hash:
                    return {"ok": False, "code": "admin_locked", "status": 401}
            args = (now, self.peer.current_write_epoch)
            if mode == "single":
                conn.create_function("device_id", 1, device_id, deterministic=True)
                where = _ACTIVE_LEASE + " AND device_id(browser_bind_hash)=?"
                args += (target_device_id.lower(),)
                locked = device_id(current_browser_hash) == target_device_id.lower()
                reason = "device_revoked"
            elif mode == "others":
                where = _ACTIVE_LEASE + " AND browser_bind_hash<>?"
                args += (current_browser_hash,)
                locked, reason = False, "revoke_others"
            else:
                conn.execute("""UPDATE system_settings SET value=CAST(value AS INTEGER)+1, updated_at=?
                                WHERE key='admin_sessions_ver'""", (now,))
                where, args = "revoked_at=0 AND expires_at>?", (now,)
                locked, reason = True, "revoke_all"
            count = conn.execute("UPDATE admin_unlock_leases SET revoked_at=?,revoked_reason=?,updated_at=? WHERE "
                                 + where, (now, reason, now, *args)).rowcount
            if locked:
                return {"admin_locked": True}
            return {"revoked_count": count, "devices": self._devices_locked(conn, now, current_browser_hash)}

    def revoke_admin_unlock_leases(self, lease_id="", *, browser_bind_hash="", admin_ver=None,
                                   reason="manual_lock", portal_tok_hash="") -> int:
        # Lock both the presented session and any others bound to this browser.
        selectors = {}
        if lease_id:
            selectors["lease_id"] = lease_id
        if browser_bind_hash:
            selectors["browser_bind_hash"] = browser_bind_hash
        if admin_ver is not None:
            selectors["admin_ver"] = admin_ver
        if not selectors and not portal_tok_hash:
            return 0
        where = " OR ".join(f"{field}=?" for field in selectors) or "0"
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
            if portal_tok_hash:
                conn.execute("""INSERT INTO admin_auth_nonces(nonce,expires_at,updated_at) VALUES(?,?,?)
                    ON CONFLICT(nonce) DO UPDATE SET expires_at=excluded.expires_at,updated_at=excluded.updated_at
                    WHERE admin_auth_nonces.expires_at<=excluded.updated_at""",
                    ("logout_fence:" + portal_tok_hash, now + 600, now))
            return conn.execute(f"""UPDATE admin_unlock_leases SET revoked_at=?,revoked_reason=?,updated_at=?
                WHERE revoked_at=0 AND expires_at>? AND ({where})""",
                (now, reason, now, now, *selectors.values())).rowcount

    @staticmethod
    def advance_active_leases_epoch(conn, old_epoch, new_epoch, now):
        """Run inside the same write transaction as the fenced epoch change."""
        if new_epoch <= old_epoch:
            raise ValueError("stale lease epoch")
        return conn.execute("""UPDATE admin_unlock_leases SET write_epoch=?,updated_at=?
            WHERE write_epoch=? AND revoked_at=0 AND expires_at>?
            AND admin_ver=CAST((SELECT value FROM system_settings WHERE key='admin_sessions_ver') AS INTEGER)""",
            (new_epoch, now, old_epoch, now)).rowcount

    @staticmethod
    def _prune_admin_unlock_leases_locked(conn, now):
        return conn.execute("DELETE FROM admin_unlock_leases WHERE expires_at<?", (now - 86400 * 7,)).rowcount

    def prune_admin_unlock_leases(self) -> int:
        with self._lock, db.closing(self._connect()) as conn, conn:
            return self._prune_admin_unlock_leases_locked(conn, db.time.time())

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
                    if k in ("lottery_pool_safety_ratio", "pool_safety_ratio", "daily_pool_override"):
                        continue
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
        if any(k == "pool_capacity_json" or str(k).endswith(("_ticket_tokens", "_hard_max", "_tier1_max"))
               for k in updates):
            raise QuotaSettingsLocked(QUOTA_LOCK_MESSAGE)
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
                    if v is None or k in ("lottery_pool_safety_ratio", "pool_safety_ratio",
                                          "daily_pool_override", "cluster_primary_node"):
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
                if updates.get("public_base_url") is not None:
                    self.public_base_url = str(updates["public_base_url"])
            finally:
                conn.close()
        return self.get_all_settings()

    def is_maintenance_closed(self) -> bool:
        try:
            return self.get_setting("site_maintenance_closed", "1") != "0"
        except Exception:
            # A read failure must never grant public access.
            return True

    def get_maintenance_message(self) -> str:
        msg = self.get_setting("site_maintenance_message", "").strip()
        return msg or DEFAULT_MAINTENANCE_MESSAGE
