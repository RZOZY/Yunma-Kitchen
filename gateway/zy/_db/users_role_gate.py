"""Discord role definitions, admission checks and versioned gate updates."""
from __future__ import annotations

from .. import db


class RoleGateConflict(ValueError):
    """The administrator edited an older revision of the role gate."""


class UsersRoleGateMixin:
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
