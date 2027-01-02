"""Per-panel preferences and the generation/reset barriers shared with peer replication."""
from __future__ import annotations

import hmac
import re
import time
from contextlib import closing

from ..token_crypto import get_portal_secret

VALID_LAYOUT_PAGES = {
    "portal": {"lottery", "arena", "ticket", "models", "records", "profile", "guide"},
    "admin": {"accounts", "keys", "quotas", "settings", "logs", "audit", "mihomo", "monitor", "admin-security"},
}
_PANEL = re.compile(r"[a-z0-9][a-z0-9_-]{1,47}")
_MAX_VERSION = 2**53 - 1


def portal_prefs_subject(did):
    return "u_" + hmac.digest(
        get_portal_secret(), f"prefs_subject:v2.8:{did}".encode("utf-8"), "sha256"
    ).hex()[:16]


def valid_subject(key, surface):
    return (surface == "admin" and key == "admin:global" or
            surface == "portal" and isinstance(key, str) and re.fullmatch(r"user:[0-9]{15,22}", key) is not None)


def valid_panel(surface, item, *, seed=False):
    return (isinstance(item, dict) and isinstance(item.get("page_id"), str)
            and item["page_id"] in VALID_LAYOUT_PAGES[surface]
            and isinstance(item.get("panel_id"), str) and _PANEL.fullmatch(item["panel_id"])
            and type(item.get("pin_mode")) is int and item["pin_mode"] in ((0, 1) if seed else (-1, 0, 1)))


def next_version(value):
    if value >= _MAX_VERSION:
        raise ValueError("布局版本已达上限")
    return value + 1


def layout_subject(conn, key, surface):
    row = conn.execute("SELECT * FROM ui_layout_subjects WHERE subject_key=? AND surface=?",
                       (key, surface)).fetchone()
    return dict(row) if row else None


def save_subject(conn, key, surface, gen, purged, epoch, node, ts):
    conn.execute("""INSERT INTO ui_layout_subjects
        (subject_key,surface,subject_gen,purged,reset_epoch,origin_node,updated_at) VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(subject_key,surface) DO UPDATE SET subject_gen=excluded.subject_gen,
        purged=excluded.purged,reset_epoch=excluded.reset_epoch,origin_node=excluded.origin_node,
        updated_at=excluded.updated_at""", (key, surface, gen, purged, epoch, node, ts))
    conn.execute("""DELETE FROM ui_layout_prefs WHERE subject_key=? AND surface=?
        AND ((?=1 AND subject_gen<=?) OR (subject_gen,reset_epoch)<(?,?))""",
                 (key, surface, purged, gen, gen, epoch))


def _snapshot(conn, key, surface, subject):
    gen, epoch = subject.get("subject_gen", 1), subject.get("reset_epoch", 0)
    items = [] if subject.get("purged") else [dict(r) for r in conn.execute("""
        SELECT page_id,panel_id,pin_mode,revision,updated_at FROM ui_layout_prefs
        WHERE subject_key=? AND surface=? AND subject_gen=? AND reset_epoch=?
        ORDER BY page_id,panel_id""", (key, surface, gen, epoch))]
    return {"surface": surface, "prefs_subject": portal_prefs_subject(key[5:]) if surface == "portal" else key,
            "subject_gen": gen, "reset_epoch": epoch, "items": items}


class LayoutPrefsMixin:
    def get_layout_prefs(self, key, surface):
        if not valid_subject(key, surface):
            raise ValueError("无效的布局主体")
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN")
            return _snapshot(conn, key, surface, layout_subject(conn, key, surface) or {})

    def write_layout_prefs(self, key, surface, body, *, session_ver=None, reset=False, now=None):
        """Return (snapshot, conflict) from the same transaction that checked the cookie and barriers."""
        if not valid_subject(key, surface) or not isinstance(body, dict) or "subject_key" in body:
            raise ValueError("无效的布局请求")
        node = self.peer.config.node_id
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            subject = layout_subject(conn, key, surface) or {}
            if surface == "portal":
                user = conn.execute("SELECT session_ver,is_banned FROM discord_users WHERE discord_id=?",
                                    (key[5:],)).fetchone()
                if (not user or user["is_banned"] or user["session_ver"] != session_ver
                        or subject.get("purged")):
                    raise PermissionError("登录状态已失效")
            gen, epoch = subject.get("subject_gen", 1), subject.get("reset_epoch", 0)
            ts = time.time() if now is None else now
            if reset:
                epoch = next_version(epoch)
                ts = max(ts, subject.get("updated_at", 0) + 1e-6)
                save_subject(conn, key, surface, gen, 0, epoch, node, ts)
            else:
                seed = body.get("seed_only", False)
                if type(seed) is not bool:
                    raise ValueError("无效的导入模式")
                if not seed and any(type(body.get(k)) is not int or body[k] != value for k, value in (
                        ("base_subject_gen", gen), ("base_reset_epoch", epoch))):
                    return _snapshot(conn, key, surface, subject), True
                items = body.get("items")
                if (not isinstance(items, list) or len(items) > 64
                        or any(not valid_panel(surface, item, seed=seed) or "subject_key" in item for item in items)):
                    raise ValueError("无效的面板布局或单次超过 64 项")
                if seed and (gen != 1 or epoch != 0 or subject.get("purged")):
                    return _snapshot(conn, key, surface, subject), False
                if not subject:
                    save_subject(conn, key, surface, gen, 0, epoch, node, ts)
                revisions = {(r[0], r[1]): r[2] for r in conn.execute("""
                    SELECT page_id,panel_id,revision FROM ui_layout_prefs
                    WHERE subject_key=? AND surface=? AND subject_gen=? AND reset_epoch=?""",
                    (key, surface, gen, epoch))}
                for item in items:
                    panel = item["page_id"], item["panel_id"]
                    current = revisions.get(panel)
                    if seed and current is not None:
                        continue
                    if current is None and len(revisions) >= 96:
                        raise ValueError("单个布局最多 96 项")
                    revision = 1 if seed else next_version(current or 1)
                    conn.execute("""INSERT INTO ui_layout_prefs
                        (subject_key,surface,page_id,panel_id,subject_gen,reset_epoch,pin_mode,revision,origin_node,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(subject_key,surface,page_id,panel_id) DO UPDATE SET
                        subject_gen=excluded.subject_gen,reset_epoch=excluded.reset_epoch,
                        pin_mode=excluded.pin_mode,revision=excluded.revision,
                        origin_node=excluded.origin_node,updated_at=excluded.updated_at""",
                        (key, surface, *panel, gen, epoch, item["pin_mode"], revision, node, ts))
                    revisions[panel] = revision
            return _snapshot(conn, key, surface, {"subject_gen": gen, "reset_epoch": epoch}), False
