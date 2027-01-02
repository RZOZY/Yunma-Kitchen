from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import db
from ..token_estimator import CARBON


RETIRED_BUCKET_IDS = ("Argon", "Pro", "Flash", "Veo", "Image", "Gemma", "pg-general")
DEFAULT_SITE_TITLE = "雲猫小锅饭"
DEFAULT_GATE_LOGIN_BTN_TEXT = "用 Discord 验证类脑身份进入"
DEFAULT_GATE_FOOT_HINT = "通过 OAuth2 安全授权进入"
DEFAULT_GATE_RULES = [
    {"icon": "shield", "text": "仅限 {guild_name} 社区成员进入", "enabled": True},
    {"icon": "lock", "text": "请妥善保管个人密钥，不要分享给他人", "enabled": True},
    {"icon": "clock", "text": "每 {cycle_days} 天需重新验证一次成员身份", "enabled": True},
]
DEFAULT_MAINTENANCE_MESSAGE = (
    f"{DEFAULT_SITE_TITLE}当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用"
    "（已中签未用额度自动豁免违规审计），整备完成后重新开锅！"
)


class _GatewayConnection(sqlite3.Connection):
    """Let the pre-V3.2 settlement writer omit the new lease_id column."""

    def execute(self, sql, parameters=(), /):
        # Only adapt the legacy positional INSERT ... SELECT. Explicit column
        # lists (including the V3.2 lease-aware writer) pass through unchanged.
        if sql.startswith("INSERT INTO upstream_attempt_events") and " ".join(sql.split()) == (
            "INSERT INTO upstream_attempt_events SELECT ?,COALESCE(MAX(node_seq),0)+1,?,?,?,? "
            "FROM upstream_attempt_events WHERE origin_node=?"
        ):
            sql = """INSERT INTO upstream_attempt_events
                (origin_node,node_seq,pt_date,bucket_id,slots_bound,updated_at)
                SELECT ?,COALESCE(MAX(node_seq),0)+1,?,?,?,? FROM upstream_attempt_events WHERE origin_node=?"""
        return super().execute(sql, parameters)


class SchemaMixin:
    @staticmethod
    def _migrate_pre_blacklist_locked(conn):
        old = conn.execute("""SELECT sql FROM sqlite_master
            WHERE type='table' AND name='discord_pre_blacklist'""").fetchone()
        rebuild = old and "check(discord_id!='')" not in "".join(old[0].lower().split())
        conn.execute("DROP INDEX IF EXISTS idx_pre_bl_unlocked_uname")
        if rebuild:
            conn.execute("ALTER TABLE discord_pre_blacklist RENAME TO discord_pre_blacklist_legacy")
        conn.execute("""CREATE TABLE IF NOT EXISTS discord_pre_blacklist (
            entry_uid TEXT PRIMARY KEY,
            username_norm TEXT NOT NULL DEFAULT '',
            discord_id TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            hit_count INTEGER NOT NULL DEFAULT 0,
            last_hit_at REAL NOT NULL DEFAULT 0,
            locked_at REAL NOT NULL DEFAULT 0,
            created_at REAL NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL DEFAULT 0,
            CHECK (discord_id != '')
        )""")
        if rebuild:
            # SQLite cannot replace a CHECK in place. Never infer an ID from an old handle.
            columns = "entry_uid,username_norm,discord_id,reason,hit_count,last_hit_at,locked_at,created_at,updated_at"
            conn.execute(f"""INSERT INTO discord_pre_blacklist ({columns})
                SELECT {columns} FROM discord_pre_blacklist_legacy WHERE discord_id != ''""")
            conn.execute("DROP TABLE discord_pre_blacklist_legacy")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_pre_bl_did
            ON discord_pre_blacklist(discord_id) WHERE discord_id != ''""")

    @staticmethod
    def _migrate_role_gate_locked(conn, now):
        settings = dict(conn.execute("""SELECT key,value FROM system_settings WHERE key IN
            ('discord_role_gate_json','discord_primary_roles_json',
             'discord_required_role_ids','discord_blocked_role_ids')"""))
        if settings.get("discord_role_gate_json", "").strip():
            return

        def ids(key):
            return set(filter(None, db.re.split(r"[,\s]+", settings[key])))

        blocked = ids("discord_blocked_role_ids")
        required = ids("discord_required_role_ids")
        # Invalid persisted rules must abort migration, never silently become an open gate.
        primary = db.json.loads(settings["discord_primary_roles_json"].strip() or "[]")
        if not isinstance(primary, list):
            raise ValueError("旧身份组配置必须为数组")
        roles = {}
        for role in primary:
            rid = role["role_id"].strip()
            if not rid or role["access"] not in ("blocked", "required", "normal"):
                raise ValueError("旧身份组配置无效")
            if role["access"] == "blocked":
                blocked.add(rid)
            elif role["access"] == "required":
                required.add(rid)
            roles[rid] = dict(role_id=rid, name=role["name"], priority=role["priority"])
        priority = max((r["priority"] for r in roles.values()), default=0)
        for rid in sorted((blocked | required) - roles.keys()):
            priority += 1
            label = "禁入组" if rid in blocked else "准入组"
            roles[rid] = dict(role_id=rid, name=f"{label} {rid}", priority=priority)
        for rid, role in roles.items():
            role["access"] = "blocked" if rid in blocked else "whitelist" if rid in required else "cosmetic"

        # An entirely vetoed allowlist previously admitted nobody.
        gate = dict(version=1, min_ranked_priority=None, pre_ranked_access={},
                    require_gate=bool(required) and required <= blocked,
                    roles=sorted(roles.values(), key=lambda role: role["priority"]))
        conn.execute("""INSERT INTO system_settings(key,value,updated_at) VALUES('discord_role_gate_json',?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                     (db._json_dumps(gate), now))
        saved = conn.execute("SELECT value FROM system_settings WHERE key='discord_role_gate_json'").fetchone()
        if not saved or db.json.loads(saved[0]) != gate:
            raise RuntimeError("门禁迁移写入校验失败")
        conn.execute("""UPDATE system_settings SET value='',updated_at=? WHERE key IN
            ('discord_primary_roles_json','discord_required_role_ids','discord_blocked_role_ids')""", (now,))

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = db.sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False,
                                  factory=_GatewayConnection)
        conn.row_factory = db.sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @staticmethod
    def _migrate_merged_panels_locked(conn, node, now):
        # Consuming each source row in this transaction makes inheritance one-shot.
        for surface, page, old, survivor in (
            ("admin", "mihomo", "flc-speed-wave", "flc-kernel"),
            ("admin", "monitor", "mon-dual-nodes", "mon-kpis"),
            ("admin", "logs", "log-history", "log-today"),
            ("portal", "records", "rec-overview", "rec-filters"),
        ):
            conn.execute("""INSERT INTO ui_layout_prefs
                (subject_key,surface,page_id,panel_id,subject_gen,reset_epoch,pin_mode,revision,origin_node,updated_at)
                SELECT p.subject_key,p.surface,p.page_id,?,p.subject_gen,p.reset_epoch,1,p.revision+1,?,?
                FROM ui_layout_prefs p LEFT JOIN ui_layout_subjects s USING(subject_key,surface)
                WHERE p.surface=? AND p.page_id=? AND p.panel_id=? AND p.pin_mode=1
                  AND (s.subject_key IS NULL OR (s.purged=0 AND s.subject_gen=p.subject_gen
                       AND s.reset_epoch=p.reset_epoch))
                ON CONFLICT(subject_key,surface,page_id,panel_id) DO UPDATE SET
                    pin_mode=1, revision=revision+1, origin_node=excluded.origin_node, updated_at=excluded.updated_at,
                    subject_gen=excluded.subject_gen, reset_epoch=excluded.reset_epoch
                WHERE (subject_gen,reset_epoch)<=(excluded.subject_gen,excluded.reset_epoch)""",
                         (survivor, node, now, surface, page, old))
            conn.execute("DELETE FROM ui_layout_prefs WHERE surface=? AND page_id=? AND panel_id=?",
                         (surface, page, old))

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS vps_metrics_history (
                        node_id TEXT NOT NULL, ts INTEGER NOT NULL,
                        cpu_percent REAL NOT NULL DEFAULT 0, cpu_quota_percent INTEGER NOT NULL DEFAULT 100,
                        mem_used_mb INTEGER NOT NULL DEFAULT 0, mem_total_mb INTEGER NOT NULL DEFAULT 0,
                        mem_percent REAL NOT NULL DEFAULT 0, disk_used_gb REAL NOT NULL DEFAULT 0,
                        disk_total_gb REAL NOT NULL DEFAULT 0, disk_percent REAL NOT NULL DEFAULT 0,
                        net_rx_kbps REAL NOT NULL DEFAULT 0, net_tx_kbps REAL NOT NULL DEFAULT 0,
                        req_ok INTEGER NOT NULL DEFAULT 0, req_err INTEGER NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0, PRIMARY KEY (node_id, ts)
                    );
                    CREATE INDEX IF NOT EXISTS idx_vps_metrics_ts ON vps_metrics_history(ts);
                    CREATE TABLE IF NOT EXISTS admin_passkeys (
                        id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT 'Passkey',
                        public_key_b64 TEXT NOT NULL, alg INTEGER NOT NULL DEFAULT -7,
                        sign_count INTEGER NOT NULL DEFAULT 0, transports_json TEXT NOT NULL DEFAULT '[]',
                        created_at REAL NOT NULL DEFAULT 0, last_used_at REAL NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0,
                        rp_id TEXT NOT NULL DEFAULT '', attachment TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS admin_auth_nonces (
                        nonce TEXT PRIMARY KEY, expires_at REAL NOT NULL, updated_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS admin_unlock_leases (
                        lease_id TEXT PRIMARY KEY, admin_ver INTEGER NOT NULL,
                        write_epoch INTEGER NOT NULL DEFAULT 0, discord_id TEXT NOT NULL DEFAULT '',
                        portal_session_ver INTEGER NOT NULL DEFAULT 0, browser_bind_hash TEXT NOT NULL DEFAULT '',
                        trusted INTEGER NOT NULL DEFAULT 0,
                        device_label TEXT NOT NULL DEFAULT '', ip_masked TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
                        last_active_at REAL NOT NULL, expires_at REAL NOT NULL,
                        revoked_at REAL NOT NULL DEFAULT 0, revoked_reason TEXT NOT NULL DEFAULT '',
                        origin_node TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_admin_unlock_browser
                        ON admin_unlock_leases(browser_bind_hash) WHERE revoked_at=0;
                    CREATE INDEX IF NOT EXISTS idx_admin_unlock_version
                        ON admin_unlock_leases(admin_ver,write_epoch) WHERE revoked_at=0;
                    CREATE INDEX IF NOT EXISTS idx_admin_unlock_expiry ON admin_unlock_leases(expires_at);
                    CREATE INDEX IF NOT EXISTS idx_admin_unlock_updated ON admin_unlock_leases(updated_at);
                    CREATE TABLE IF NOT EXISTS pre_blacklist_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        entry_uid TEXT NOT NULL,
                        action TEXT NOT NULL,
                        username_norm TEXT NOT NULL DEFAULT '',
                        discord_id TEXT NOT NULL DEFAULT '',
                        detail TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS ui_layout_subjects (
                        subject_key TEXT NOT NULL, surface TEXT NOT NULL,
                        subject_gen INTEGER NOT NULL DEFAULT 1, purged INTEGER NOT NULL DEFAULT 0,
                        reset_epoch INTEGER NOT NULL DEFAULT 0,
                        origin_node TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (subject_key, surface),
                        CHECK (surface IN ('portal', 'admin')),
                        CHECK ((surface = 'admin' AND subject_key = 'admin:global' AND purged = 0)
                            OR (surface = 'portal' AND subject_key GLOB 'user:[0-9]*')),
                        CHECK (subject_gen >= 1 AND purged IN (0, 1) AND reset_epoch >= 0)
                    );
                    CREATE INDEX IF NOT EXISTS idx_ui_layout_subjects_updated ON ui_layout_subjects(updated_at);
                    CREATE TABLE IF NOT EXISTS ui_layout_prefs (
                        subject_key TEXT NOT NULL, surface TEXT NOT NULL,
                        page_id TEXT NOT NULL, panel_id TEXT NOT NULL,
                        subject_gen INTEGER NOT NULL DEFAULT 1, reset_epoch INTEGER NOT NULL DEFAULT 0,
                        pin_mode INTEGER NOT NULL DEFAULT -1, revision INTEGER NOT NULL DEFAULT 1,
                        origin_node TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (subject_key, surface, page_id, panel_id),
                        CHECK (surface IN ('portal', 'admin')),
                        CHECK ((surface = 'admin' AND subject_key = 'admin:global')
                            OR (surface = 'portal' AND subject_key GLOB 'user:[0-9]*')),
                        CHECK (pin_mode IN (-1, 0, 1)),
                        CHECK (subject_gen >= 1 AND reset_epoch >= 0 AND revision >= 1)
                    );
                    CREATE INDEX IF NOT EXISTS idx_ui_layout_prefs_updated ON ui_layout_prefs(updated_at);
                    CREATE TABLE IF NOT EXISTS peer_tombstones (
                        entity_type TEXT NOT NULL, entity_key TEXT NOT NULL,
                        deleted_at REAL NOT NULL, origin_node TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY(entity_type, entity_key)
                    );
                    CREATE TABLE IF NOT EXISTS peer_usage_shards (
                        origin_node TEXT NOT NULL, shard_kind TEXT NOT NULL, natural_key TEXT NOT NULL,
                        count_a INTEGER NOT NULL DEFAULT 0, count_b INTEGER NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(origin_node, shard_kind, natural_key)
                    );
                    CREATE INDEX IF NOT EXISTS idx_peer_usage_key ON peer_usage_shards(shard_kind,natural_key);
                    CREATE TABLE IF NOT EXISTS peer_grant_call_shards (
                        origin_node TEXT, natural_key TEXT, v24_calls INTEGER NOT NULL,
                        v24_cost INTEGER NOT NULL, updated_at REAL NOT NULL,
                        PRIMARY KEY(origin_node,natural_key));
                    CREATE INDEX IF NOT EXISTS idx_peer_grant_call_key ON peer_grant_call_shards(natural_key);
                    CREATE TABLE IF NOT EXISTS upstream_attempt_events (
                        origin_node TEXT, node_seq INTEGER, pt_date TEXT, bucket_id TEXT,
                        slots_bound INTEGER NOT NULL, updated_at REAL NOT NULL,
                        lease_id TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY(origin_node,node_seq));
                    CREATE INDEX IF NOT EXISTS idx_attempt_pool ON upstream_attempt_events(pt_date,bucket_id);
                    CREATE TABLE IF NOT EXISTS quota_grant_leases (
                        lease_id TEXT PRIMARY KEY, natural_key TEXT NOT NULL, bucket_id TEXT NOT NULL,
                        grant_gen INTEGER NOT NULL, write_epoch INTEGER NOT NULL, origin_node TEXT NOT NULL,
                        origin_boot_seq INTEGER NOT NULL, is_admin_lease INTEGER NOT NULL,
                        cost INTEGER NOT NULL, est_slots_bound INTEGER NOT NULL,
                        created_at REAL NOT NULL, updated_at REAL NOT NULL, state TEXT NOT NULL,
                        pt_date TEXT DEFAULT '', subject_id TEXT DEFAULT '', key_id TEXT DEFAULT '',
                        benchmark INTEGER DEFAULT 0);
                    CREATE INDEX IF NOT EXISTS idx_lease_grant ON quota_grant_leases(natural_key,state,grant_gen);
                    CREATE INDEX IF NOT EXISTS idx_lease_bucket ON quota_grant_leases(state,bucket_id);
                    CREATE INDEX IF NOT EXISTS idx_lease_terminal_age ON quota_grant_leases(updated_at,created_at)
                        WHERE state IN ('committed','released');
                    CREATE TABLE IF NOT EXISTS quota_lease_refunds (
                        lease_id TEXT PRIMARY KEY, discord_id TEXT NOT NULL, bucket_id TEXT NOT NULL,
                        natural_key TEXT NOT NULL, grant_gen INTEGER NOT NULL, refunded_cost INTEGER NOT NULL,
                        resolution TEXT NOT NULL, comp_natural_key TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS gateway_local (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS pending_settlements (lease_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS matrix_snapshots (
                        bucket_id TEXT PRIMARY KEY, pt_date TEXT, sampled_at REAL, payload TEXT, watermarks TEXT);

                    CREATE TABLE IF NOT EXISTS quota_tiers (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        daily_total_limit INTEGER NOT NULL DEFAULT -1,
                        bucket_limits_json TEXT NOT NULL DEFAULT '{}',
                        fallback_bucket_limit INTEGER NOT NULL DEFAULT 25,
                        rpm_limit INTEGER NOT NULL DEFAULT 10,
                        allowed_models_json TEXT NOT NULL DEFAULT '[]',
                        allowed_account_tiers_json TEXT NOT NULL DEFAULT '[]',
                        discord_role_id TEXT DEFAULT NULL,
                        priority INTEGER NOT NULL DEFAULT 100,
                        updated_at REAL NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS model_buckets (
                        id TEXT PRIMARY KEY,
                        display_name TEXT NOT NULL,
                        match_patterns_json TEXT NOT NULL DEFAULT '[]',
                        default_daily_limit INTEGER NOT NULL DEFAULT 25,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        sort_order INTEGER NOT NULL DEFAULT 100,
                        updated_at REAL NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS user_standing_ledger (
                        discord_id TEXT PRIMARY KEY, username TEXT, global_name TEXT,
                        penalty_stacks INTEGER NOT NULL DEFAULT 0,
                        application_frozen INTEGER NOT NULL DEFAULT 0,
                        freeze_reason TEXT NOT NULL DEFAULT '',
                        ban_count INTEGER NOT NULL DEFAULT 0,
                        permanent_banned INTEGER NOT NULL DEFAULT 0,
                        last_ban_reason TEXT NOT NULL DEFAULT '',
                        updated_at REAL NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS discord_users (
                        discord_id TEXT PRIMARY KEY,
                        username TEXT NOT NULL DEFAULT '',
                        global_name TEXT NOT NULL DEFAULT '',
                        avatar TEXT NOT NULL DEFAULT '',
                        guild_id TEXT NOT NULL DEFAULT '',
                        guild_verified_at REAL NOT NULL DEFAULT 0,
                        tier_id TEXT NOT NULL DEFAULT 'default',
                        roles_json TEXT NOT NULL DEFAULT '[]',
                        custom_total_limit INTEGER DEFAULT NULL,
                        custom_bucket_limits_json TEXT DEFAULT NULL,
                        custom_rpm_limit INTEGER DEFAULT NULL,
                        is_banned INTEGER NOT NULL DEFAULT 0,
                        ban_reason TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS api_keys (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        key_value TEXT NOT NULL UNIQUE,
                        key_id TEXT NOT NULL UNIQUE,
                        owner_type TEXT NOT NULL DEFAULT 'manual',
                        discord_id TEXT DEFAULT NULL,
                        name TEXT NOT NULL DEFAULT 'friend',
                        enabled INTEGER NOT NULL DEFAULT 1,
                        allow_web_search INTEGER NOT NULL DEFAULT 1,
                        expires_at REAL DEFAULT NULL,
                        total_limit INTEGER NOT NULL DEFAULT -1,
                        total_used INTEGER NOT NULL DEFAULT 0,
                        daily_total_override INTEGER DEFAULT NULL,
                        bucket_limits_override_json TEXT DEFAULT NULL,
                        rpm_override INTEGER DEFAULT NULL,
                        allowed_models_json TEXT NOT NULL DEFAULT '[]',
                        allowed_account_tiers_json TEXT NOT NULL DEFAULT '[]',
                        save_payload INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_api_keys_discord ON api_keys(discord_id);

                    CREATE TABLE IF NOT EXISTS daily_usage (
                        subject_id TEXT NOT NULL,
                        pt_date TEXT NOT NULL,
                        bucket_id TEXT NOT NULL,
                        success_count INTEGER NOT NULL DEFAULT 0,
                        error_count INTEGER NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (subject_id, pt_date, bucket_id)
                    );

                    CREATE TABLE IF NOT EXISTS request_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts REAL NOT NULL,
                        pt_date TEXT NOT NULL,
                        key_id TEXT NOT NULL DEFAULT '',
                        key_name TEXT NOT NULL DEFAULT '',
                        discord_id TEXT DEFAULT NULL,
                        protocol TEXT NOT NULL DEFAULT 'openai',
                        model TEXT NOT NULL DEFAULT '',
                        bucket_id TEXT NOT NULL DEFAULT 'other',
                        upstream_account TEXT NOT NULL DEFAULT '',
                        status_code INTEGER NOT NULL DEFAULT 200,
                        duration_ms REAL NOT NULL DEFAULT 0,
                        is_stream INTEGER NOT NULL DEFAULT 0,
                        is_cache INTEGER NOT NULL DEFAULT 0,
                        prompt_tokens INTEGER NOT NULL DEFAULT 0,
                        completion_tokens INTEGER NOT NULL DEFAULT 0,
                        total_tokens INTEGER NOT NULL DEFAULT 0,
                        error_type TEXT NOT NULL DEFAULT '',
                        error_message TEXT NOT NULL DEFAULT '',
                        request_payload TEXT DEFAULT NULL,
                        response_payload TEXT DEFAULT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_request_logs_ts ON request_logs(ts DESC);
                    CREATE INDEX IF NOT EXISTS idx_request_logs_key ON request_logs(key_id, ts DESC);

                    CREATE TABLE IF NOT EXISTS system_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL DEFAULT '',
                        updated_at REAL NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS observed_user_agents (
                        user_agent TEXT PRIMARY KEY,
                        request_count INTEGER NOT NULL DEFAULT 0,
                        flagged_count INTEGER NOT NULL DEFAULT 0,
                        last_seen REAL NOT NULL DEFAULT 0,
                        sample_discord_ids_json TEXT NOT NULL DEFAULT '[]'
                    );

                    CREATE TABLE IF NOT EXISTS lottery_windows (
                        pt_date TEXT NOT NULL,
                        window_idx INTEGER NOT NULL,
                        label_bjt TEXT NOT NULL DEFAULT '',
                        start_ts REAL NOT NULL,
                        end_ts REAL NOT NULL,
                        is_bonus INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'pending',
                        server_seed TEXT NOT NULL,
                        seed_hash TEXT NOT NULL,
                        summary_json TEXT NOT NULL DEFAULT '{}',
                        settled_at REAL NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL DEFAULT 0,
                        PRIMARY KEY (pt_date, window_idx)
                    );

                    CREATE TABLE IF NOT EXISTS lottery_applications (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        pt_date TEXT NOT NULL,
                        window_idx INTEGER NOT NULL,
                        discord_id TEXT NOT NULL,
                        bucket_id TEXT NOT NULL,
                        requested_quota INTEGER NOT NULL,
                        weight_preview REAL NOT NULL DEFAULT 1.0,
                        final_weight REAL NOT NULL DEFAULT 0,
                        draw_score REAL NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'pending',
                        granted_quota INTEGER NOT NULL DEFAULT 0,
                        note TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0,
                        UNIQUE (pt_date, window_idx, discord_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_lottery_apps_win
                        ON lottery_applications(pt_date, window_idx, status);

                    CREATE INDEX IF NOT EXISTS idx_arena_settled ON lottery_applications
                        (discord_id,pt_date DESC,window_idx DESC,id DESC) WHERE status IN ('won','lost');

                    CREATE TABLE IF NOT EXISTS quota_grants (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        pt_date TEXT NOT NULL,
                        window_idx INTEGER NOT NULL,
                        discord_id TEXT NOT NULL,
                        bucket_id TEXT NOT NULL,
                        granted_quota INTEGER NOT NULL,
                        easter_egg_quota INTEGER NOT NULL DEFAULT 0,
                        used_valid INTEGER NOT NULL DEFAULT 0,
                        returned_quota INTEGER NOT NULL DEFAULT 0,
                        returned_eligible INTEGER NOT NULL DEFAULT 0,
                        junk_strikes INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        expires_at REAL NOT NULL DEFAULT 0,
                        audit_status TEXT NOT NULL DEFAULT 'pending',
                        waste_ratio REAL DEFAULT NULL,
                        created_at REAL NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_quota_grants_user_day
                        ON quota_grants(discord_id, pt_date, status);

                    CREATE TABLE IF NOT EXISTS penalty_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        discord_id TEXT NOT NULL,
                        pt_date TEXT NOT NULL,
                        reason_code TEXT NOT NULL,
                        delta_stacks INTEGER NOT NULL,
                        stacks_after INTEGER NOT NULL,
                        snapshot TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_penalty_events_user
                        ON penalty_events(discord_id, created_at DESC);

                    CREATE TABLE IF NOT EXISTS penalty_appeals (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        discord_id TEXT NOT NULL,
                        stacks_at_submit INTEGER NOT NULL DEFAULT 0,
                        frozen_at_submit INTEGER NOT NULL DEFAULT 0,
                        user_reason TEXT NOT NULL,
                        events_snapshot_json TEXT NOT NULL DEFAULT '[]',
                        status TEXT NOT NULL DEFAULT 'pending',
                        admin_reply TEXT NOT NULL DEFAULT '',
                        resolved_at REAL NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_penalty_appeals_status
                        ON penalty_appeals(status, created_at DESC);
                    """
                )
                now = db.time.time()

                # Keep ALTER TABLE and the one-time backfill in the same transaction.
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM gateway_local WHERE key='fenced'")
                self._ensure_columns(conn, "upstream_attempt_events", [("lease_id", "TEXT NOT NULL DEFAULT ''")])
                self._migrate_merged_panels_locked(conn, self.peer.config.node_id, now)
                self._migrate_pre_blacklist_locked(conn)
                self._ensure_columns(conn, "admin_passkeys", [
                    ("rp_id", "TEXT NOT NULL DEFAULT ''"),
                    ("attachment", "TEXT NOT NULL DEFAULT ''"),
                ])
                self._ensure_columns(conn, "admin_unlock_leases", [
                    ("trusted", "INTEGER NOT NULL DEFAULT 0"),
                    ("device_label", "TEXT NOT NULL DEFAULT ''"),
                    ("ip_masked", "TEXT NOT NULL DEFAULT ''"),
                ])
                self._prune_admin_unlock_leases_locked(conn, now)
                self._ensure_columns(conn, "penalty_appeals", [
                    ("appeal_type", "TEXT DEFAULT 'penalty'"),
                    ("ban_reason_snapshot", "TEXT DEFAULT ''"),
                ])
                legacy_lease = "activated_until" not in {
                    col[1] for col in conn.execute("PRAGMA table_info(discord_users)")
                }
                self._ensure_columns(conn, "vps_metrics_history", [("cpu_quota_percent", "INTEGER NOT NULL DEFAULT 100")])
                if self.peer.config.node_id != "azure-hk" and conn.execute("""
                    INSERT OR IGNORE INTO system_settings (key, value, updated_at)
                    VALUES ('v304_purged_azure_hk', '1', ?)
                """, (now,)).rowcount:
                    self.peer.tombstone(conn, "retired_vps_node", "azure-hk", now, persist=True)
                    conn.execute("DELETE FROM vps_metrics_history WHERE node_id='azure-hk'")
                legacy_grants = "calls_valid" not in {c[1] for c in conn.execute("PRAGMA table_info(quota_grants)")}
                self._ensure_columns(conn, "request_logs", [
                    ("est_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
                    ("ticket_cost", "INTEGER NOT NULL DEFAULT 0"),
                    ("upstream_total_tokens", "INTEGER NOT NULL DEFAULT 0"),
                    ("upstream_retries", "INTEGER NOT NULL DEFAULT 0"),
                    ("billed_tickets", "INTEGER NOT NULL DEFAULT 0"),
                ])
                # A deferred lease replay repairs ticket_cost after the log was inserted.
                conn.execute("""CREATE TRIGGER IF NOT EXISTS request_logs_replay_billing
                    AFTER UPDATE OF ticket_cost ON request_logs
                    WHEN NEW.ticket_cost != NEW.billed_tickets
                    BEGIN
                        UPDATE request_logs SET billed_tickets=NEW.ticket_cost WHERE id=NEW.id;
                    END""")
                lease_columns = {c[1] for c in conn.execute("PRAGMA table_info(quota_grant_leases)")}
                self._ensure_columns(conn, "quota_grant_leases", [
                    ("reserve_cost", "INTEGER NOT NULL DEFAULT 1"),
                    ("actual_cost", "INTEGER NOT NULL DEFAULT 0"),
                    ("unit_tokens", "INTEGER NOT NULL DEFAULT 100000"),
                ])
                # V2.4 stored the original reservation (including admin zero) in cost.
                if "reserve_cost" not in lease_columns:
                    conn.execute("UPDATE quota_grant_leases SET reserve_cost=cost")
                if "actual_cost" not in lease_columns:
                    conn.execute("UPDATE quota_grant_leases SET actual_cost=cost WHERE state='committed'")
                self._ensure_columns(conn, "quota_grants", [
                    ("calls_valid", "INTEGER NOT NULL DEFAULT 0"),
                    ("grant_gen", "INTEGER NOT NULL DEFAULT 1"),
                    ("gen_used_offset", "INTEGER NOT NULL DEFAULT 0"),
                    ("orphaned_locked_quota", "INTEGER NOT NULL DEFAULT 0"),
                    ("reclaimed_quota", "INTEGER NOT NULL DEFAULT 0"),
                    ("shortened_exempt", "INTEGER NOT NULL DEFAULT 0"),
                    ("easter_egg_quota", "INTEGER NOT NULL DEFAULT 0"),
                    ("expires_at", "REAL NOT NULL DEFAULT 0"),
                ])
                conn.execute("CREATE INDEX IF NOT EXISTS idx_quota_grants_expires ON quota_grants(status, expires_at)")
                self._ensure_columns(conn, "lottery_windows", [("manual_override", "INTEGER NOT NULL DEFAULT 0")])
                conn.execute("CREATE INDEX IF NOT EXISTS idx_logs_user_time ON request_logs(discord_id, ts DESC)")
                self._ensure_columns(
                    conn,
                    "model_buckets",
                    [
                        ("min_claim", "INTEGER NOT NULL DEFAULT 30"),
                        ("max_claim", "INTEGER NOT NULL DEFAULT 50"),
                        ("daily_pool_override", "INTEGER NOT NULL DEFAULT -1"),
                    ],
                )
                self._ensure_columns(
                    conn,
                    "discord_users",
                    [
                        ("guild_status", "TEXT NOT NULL DEFAULT 'active'"),
                        ("revoke_reason", "TEXT NOT NULL DEFAULT ''"),
                        ("session_ver", "INTEGER NOT NULL DEFAULT 1"),
                        ("banned_at", "REAL DEFAULT 0"),
                        ("ban_expires_at", "REAL DEFAULT 0"),
                        ("code_strike_count", "INTEGER DEFAULT 0"),
                        ("last_code_strike_at", "REAL DEFAULT 0"),
                        ("last_risk_reason", "TEXT DEFAULT ''"),
                        ("activated_at", "REAL NOT NULL DEFAULT 0"),
                        ("activated_until", "REAL NOT NULL DEFAULT 0"),
                        ("reverify_backoff_until", "REAL NOT NULL DEFAULT 0"),
                        ("oauth_access_token_enc", "TEXT NOT NULL DEFAULT ''"),
                        ("oauth_refresh_token_enc", "TEXT NOT NULL DEFAULT ''"),
                        ("oauth_token_expires_at", "REAL NOT NULL DEFAULT 0"),
                        ("recent_uas_json", "TEXT NOT NULL DEFAULT '[]'"),
                        ("ua_flag_count", "INTEGER NOT NULL DEFAULT 0"),
                        ("last_flagged_ua", "TEXT NOT NULL DEFAULT ''"),
                        ("penalty_stacks", "INTEGER NOT NULL DEFAULT 0"),
                        ("application_frozen", "INTEGER NOT NULL DEFAULT 0"),
                        ("freeze_reason", "TEXT NOT NULL DEFAULT ''"),
                        ("loss_streak_date", "TEXT NOT NULL DEFAULT ''"),
                        ("daily_loss_streak", "INTEGER NOT NULL DEFAULT 0"),
                    ],
                )
                self._ensure_columns(
                    conn,
                    "request_logs",
                    [
                        ("client_ua", "TEXT NOT NULL DEFAULT ''"),
                        ("client_ip", "TEXT NOT NULL DEFAULT ''"),
                        ("ua_flagged", "INTEGER NOT NULL DEFAULT 0"),
                    ],
                )
                self._ensure_columns(conn, "quota_grants", [("compensated", "INTEGER NOT NULL DEFAULT 0")])
                self._ensure_columns(conn, "lottery_applications", [("compensated", "INTEGER NOT NULL DEFAULT 0")])
                if legacy_lease:
                    conn.execute("UPDATE discord_users SET activated_at=?, activated_until=?", (now, now + 7*86400))
                conn.execute("""UPDATE discord_users SET banned_at=?, ban_expires_at=?, updated_at=?
                                WHERE is_banned=1 AND COALESCE(ban_expires_at,0)=0""", (now, now+7*86400, now))
                clocks = [("last_violation_at", "REAL NOT NULL DEFAULT 0"),
                          ("last_decay_at", "REAL NOT NULL DEFAULT 0"),
                          ("freeze_source", "TEXT NOT NULL DEFAULT ''")]
                self._ensure_columns(conn, "discord_users", clocks)
                self._ensure_columns(conn, "user_standing_ledger", clocks + [
                    ("avatar", "TEXT NOT NULL DEFAULT ''"), ("roles_json", "TEXT NOT NULL DEFAULT '[]'"),
                    ("expired_at", "REAL NOT NULL DEFAULT 0")])
                for table in ("discord_users", "user_standing_ledger"):
                    conn.execute(f"""UPDATE {table} SET penalty_stacks=MIN(4,MAX(0,penalty_stacks)),
                        last_violation_at=CASE WHEN last_violation_at=0 AND penalty_stacks>0 THEN
                            COALESCE(NULLIF(updated_at,0),?) ELSE last_violation_at END,
                        freeze_source=CASE WHEN freeze_source='' AND application_frozen THEN
                            CASE WHEN penalty_stacks>=3 AND freeze_reason LIKE '累计违规%' THEN 'auto_stacks'
                            ELSE 'admin_manual' END ELSE freeze_source END""", (now,))
                conn.execute("""INSERT OR IGNORE INTO user_standing_ledger
                    (discord_id,username,global_name,penalty_stacks,application_frozen,freeze_reason,updated_at)
                    SELECT discord_id,username,global_name,penalty_stacks,application_frozen,freeze_reason,updated_at
                    FROM discord_users""")
                for (did,) in conn.execute("SELECT discord_id FROM discord_users u WHERE EXISTS (SELECT 1 FROM user_standing_ledger l WHERE l.discord_id=u.discord_id AND l.updated_at<=u.updated_at AND (l.avatar!=u.avatar OR l.roles_json!=u.roles_json OR l.last_violation_at!=u.last_violation_at OR l.freeze_source!=u.freeze_source))"):
                    self._sync_standing_locked(conn, did, conn.execute("SELECT updated_at FROM discord_users WHERE discord_id=?", (did,)).fetchone()[0])
                conn.execute("""DELETE FROM api_keys WHERE owner_type!='discord' OR discord_id IS NULL
                    OR TRIM(discord_id)='' OR NOT EXISTS
                    (SELECT 1 FROM discord_users u WHERE u.discord_id=api_keys.discord_id)""")
                conn.execute("""UPDATE api_keys SET enabled=0,updated_at=? WHERE enabled=1
                    AND discord_id IN (SELECT discord_id FROM discord_users WHERE is_banned=1)""", (now,))
                conn.execute("CREATE INDEX IF NOT EXISTS idx_users_lease ON discord_users(is_banned, activated_until)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_users_ban ON discord_users(is_banned, ban_expires_at)")
                for retired_id in RETIRED_BUCKET_IDS:
                    conn.execute("DELETE FROM model_buckets WHERE id = ?", (retired_id,))

                # Seamlessly migrate legacy 7-series buckets & live user records to GGGateway 1:1 pg-* model entries
                for legacy_low, pg_id in db.LEGACY_BUCKET_TO_PG_ID.items():
                    # Retire obsolete aliases in place below. Renaming them can collide
                    # with a grant already issued under the canonical ID.
                    if db.is_retired_ai_studio_model(pg_id):
                        continue
                    old_rows = conn.execute(
                        "SELECT * FROM model_buckets WHERE LOWER(id) = ?", (legacy_low,)
                    ).fetchall()
                    for orow in old_rows:
                        old_id = str(orow["id"])
                        if old_id == pg_id:
                            continue
                        # Preserve admin custom pool override if set on the legacy row
                        ov_val = int(orow["daily_pool_override"] if "daily_pool_override" in orow.keys() else -1)
                        target_spec = next((b for b in db.DEFAULT_MODEL_BUCKETS if b["id"] == pg_id), None)
                        if target_spec is not None:
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO model_buckets
                                (id, display_name, match_patterns_json, default_daily_limit, min_claim, max_claim,
                                 daily_pool_override, enabled, sort_order, updated_at)
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    pg_id,
                                    target_spec["display_name"],
                                    db._json_dumps(target_spec["match_patterns"]),
                                    int(orow["default_daily_limit"] or target_spec["default_daily_limit"]),
                                    int(target_spec["min_claim"]),
                                    int(target_spec["max_claim"]),
                                    ov_val,
                                    int(orow["enabled"]),
                                    int(target_spec["sort_order"]),
                                    now,
                                ),
                            )
                        conn.execute("DELETE FROM model_buckets WHERE id = ?", (old_id,))
                        conn.execute("UPDATE quota_grants SET bucket_id = ? WHERE bucket_id = ?", (pg_id, old_id))
                        conn.execute("UPDATE lottery_applications SET bucket_id = ? WHERE bucket_id = ?", (pg_id, old_id))
                        conn.execute(
                            "UPDATE OR IGNORE daily_usage SET bucket_id = ? WHERE bucket_id = ?",
                            (pg_id, old_id),
                        )
                        conn.execute("DELETE FROM daily_usage WHERE bucket_id = ?", (old_id,))
                        conn.execute("UPDATE request_logs SET bucket_id = ? WHERE bucket_id = ?", (pg_id, old_id))

                if legacy_grants:
                    conn.execute("UPDATE quota_grants SET calls_valid=used_valid")
                # Pre-V2.4 reissues could share a natural key. Keep each older
                # balance in the ledger without counting it against the live reissue.
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='uq_grant_natural'").fetchone():
                    duplicates = conn.execute("""SELECT id FROM (
                        SELECT id, ROW_NUMBER() OVER (PARTITION BY pt_date,window_idx,discord_id,bucket_id
                            ORDER BY created_at DESC,id DESC) AS issue FROM quota_grants
                        ) WHERE issue>1""").fetchall()
                    if duplicates:
                        self._ensure_columns(conn, "quota_grants", [("legacy_window_idx", "INTEGER")])
                        # Reserve high positive IDs outside scheduled and compensation windows.
                        last = max(2**52, conn.execute("SELECT MAX(window_idx) FROM quota_grants").fetchone()[0])
                        conn.executemany("""UPDATE quota_grants SET legacy_window_idx=window_idx,
                            window_idx=?,status=CASE WHEN status IN ('pending','active') THEN 'expired' ELSE status END,
                            audit_status=CASE WHEN audit_status='pending' THEN 'exempt_reissue' ELSE audit_status END
                            WHERE id=?""", [(last+i, row[0]) for i, row in enumerate(duplicates, 1)])
                    conn.execute("""CREATE UNIQUE INDEX uq_grant_natural
                        ON quota_grants(pt_date,window_idx,discord_id,bucket_id)""")

                # Include grants whose bucket was already deleted on another node.
                historical_ids = conn.execute(
                    """SELECT id FROM model_buckets UNION SELECT bucket_id FROM quota_grants
                       UNION SELECT bucket_id FROM lottery_applications WHERE status='pending'"""
                ).fetchall()
                for (bid,) in historical_ids:
                    if not db.is_retired_ai_studio_model(bid) and bid not in RETIRED_BUCKET_IDS:
                        continue
                    conn.execute(
                        """UPDATE quota_grants SET audit_status='exempt_retired', updated_at=?, status='expired'
                           WHERE bucket_id=? AND (status IN ('active','pending') OR audit_status='pending')""",
                        (now, bid),
                    )
                    conn.execute("""UPDATE lottery_applications SET status='cancelled',updated_at=?
                                    WHERE bucket_id=? AND status='pending'""", (now, bid))
                    conn.execute("DELETE FROM model_buckets WHERE id=?", (bid,))

                # Keep custom catalog metadata for history, but only offer the approved pools.
                active_ids = [b["id"] for b in db.DEFAULT_MODEL_BUCKETS]
                conn.execute("""UPDATE model_buckets SET enabled=0,updated_at=? WHERE enabled!=0
                    AND id NOT IN (SELECT value FROM json_each(?))""", (now, db._json_dumps(active_ids)))
                for b in db.DEFAULT_MODEL_BUCKETS:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO model_buckets
                        (id, display_name, match_patterns_json, default_daily_limit, min_claim, max_claim,
                         daily_pool_override, enabled, sort_order, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            b["id"],
                            b["display_name"],
                            db._json_dumps(b["match_patterns"]),
                            int(b["default_daily_limit"]),
                            int(b.get("min_claim", 30)),
                            int(b.get("max_claim", 50)),
                            int(b.get("daily_pool_override", -1)),
                            1 if b.get("enabled", True) else 0,
                            int(b.get("sort_order", 100)),
                            now,
                        ),
                    )
                    conn.execute(
                        "UPDATE model_buckets SET sort_order = ?, match_patterns_json = ? WHERE id = ?",
                        (int(b.get("sort_order", 100)), db._json_dumps(b["match_patterns"]), b["id"]),
                    )
                # Seed default Discord charity tier
                tier_description = "社区服务器成员默认每日配额（北京时间 15:00 或 16:00 自动刷新）"
                default_bucket_map = {
                    b["id"]: int(b["default_daily_limit"]) for b in db.DEFAULT_MODEL_BUCKETS
                }
                conn.execute(
                    """
                    INSERT OR IGNORE INTO quota_tiers
                    (id, name, description, daily_total_limit, bucket_limits_json, fallback_bucket_limit,
                     rpm_limit, allowed_models_json, allowed_account_tiers_json, discord_role_id, priority, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "default",
                        "公益默认档",
                        tier_description,
                        db.UNLIMITED,
                        db._json_dumps(default_bucket_map),
                        25,
                        10,
                        "[]",
                        "[]",
                        None,
                        100,
                        now,
                    ),
                )
                # Sync standardized pg-* model entries into default tier and remove legacy keys
                trow = conn.execute(
                    "SELECT bucket_limits_json FROM quota_tiers WHERE id = 'default'"
                ).fetchone()
                if trow is not None:
                    cur_bmap = db._json_loads(trow["bucket_limits_json"], {})
                    changed_bmap = False
                    for bk in ("Image", "Gemma", "4C", "4N", "4He", "4H", "3.1-Pro", "3.8-Flash", "Flash-Lite"):
                        if bk in cur_bmap:
                            old_v = cur_bmap.pop(bk, None)
                            mapped_pg = db.LEGACY_BUCKET_TO_PG_ID.get(bk.lower())
                            if mapped_pg and mapped_pg not in cur_bmap and isinstance(old_v, int):
                                cur_bmap[mapped_pg] = old_v
                            changed_bmap = True
                    for bk in list(cur_bmap):
                        if db.is_retired_ai_studio_model(bk):
                            del cur_bmap[bk]
                            changed_bmap = True
                    for bk, bv in default_bucket_map.items():
                        if bk not in cur_bmap:
                            cur_bmap[bk] = bv
                            changed_bmap = True
                    if changed_bmap:
                        conn.execute(
                            "UPDATE quota_tiers SET bucket_limits_json=?, updated_at=? WHERE id='default'",
                            (db._json_dumps(cur_bmap), now),
                        )
                default_settings = {
                    "site_title": DEFAULT_SITE_TITLE,
                    "site_tagline": "",
                    "site_announcements_json": "[]",
                    "gate_subtitle": "",
                    "gate_login_btn_text": DEFAULT_GATE_LOGIN_BTN_TEXT,
                    "gate_foot_hint": DEFAULT_GATE_FOOT_HINT,
                    "gate_rules_json": db._json_dumps(DEFAULT_GATE_RULES),
                    "site_announcement": "",
                    "site_maintenance_closed": "0" if db.os.getenv("SITE_MAINTENANCE_CLOSED", "0") == "0" else "1",
                    "site_maintenance_message": DEFAULT_MAINTENANCE_MESSAGE,
                    "discord_client_id": db.os.getenv("DISCORD_CLIENT_ID", ""),
                    "discord_client_secret": db.os.getenv("DISCORD_CLIENT_SECRET", ""),
                    "discord_redirect_uri": db.os.getenv("DISCORD_REDIRECT_URI", "").strip(),
                    "discord_allowed_guild_ids": db.os.getenv("DISCORD_ALLOWED_GUILD_IDS", "1134557553011998840"),
                    "discord_required_role_ids": db.os.getenv("DISCORD_REQUIRED_ROLE_IDS", ""),
                    "discord_blocked_role_ids": db.os.getenv("DISCORD_BLOCKED_ROLE_IDS", ""),
                    "discord_guild_name": db.os.getenv("DISCORD_GUILD_NAME", "类脑ΟΔΥΣΣΕΙΑ"),
                    "discord_guild_invite_url": "",
                    "discord_auth_mode": "oauth_guild",  # oauth_guild (zero-Bot guilds.members.read) | bot_role
                    "discord_bot_token": "",  # optional Bot token
                    "discord_primary_roles_json": "[]",
                    "portal_activation_days": db.os.getenv("PORTAL_ACTIVATION_DAYS", "7"),
                    "discord_reverify_hours": db.os.getenv("DISCORD_REVERIFY_HOURS", "24"),
                    "lottery_mode_enabled": db.os.getenv("LOTTERY_MODE_ENABLED", "1"),
                    "lottery_window_times_bjt": db.os.getenv("LOTTERY_WINDOW_TIMES_BJT", db.DEFAULT_WINDOW_TIMES_BJT),
                    "lottery_window_minutes": db.os.getenv("LOTTERY_WINDOW_MINUTES", str(db.DEFAULT_WINDOW_MINUTES)),
                    "lottery_weight_alpha": db.os.getenv("LOTTERY_WEIGHT_ALPHA", str(db.DEFAULT_WEIGHT_ALPHA)),
                    "lottery_pity_multiplier": db.os.getenv("LOTTERY_PITY_MULTIPLIER", str(db.DEFAULT_PITY_MULTIPLIER)),
                    "lottery_penalty_factor": db.os.getenv("LOTTERY_PENALTY_FACTOR", str(db.DEFAULT_PENALTY_FACTOR)),
                    **db.THRESHOLDS,
                    "upstream_bucket_caps_json": "",
                    "ua_filter_mode": db.os.getenv("UA_FILTER_MODE", "audit"),
                    "ua_denylist_patterns": db.serialize_ua_patterns(db.DEFAULT_UA_DENYLIST),
                    "ua_allowlist_patterns": db.serialize_ua_patterns(db.DEFAULT_UA_ALLOWLIST),
                    "global_save_payload": "0",  # privacy-first default OFF
                    "mihomo_subscription_url": "",
                    "mihomo_proxy_enabled": "1",
                    "mihomo_selected_node": "",
                    "mihomo_region_allow_keywords": "TW|台湾",
                    "mihomo_auto_failover": "1",
                    "mihomo_last_failover_at": "0",
                    "mihomo_last_failover_reason": "",
                    "mihomo_auto_url_test": "0",
                    "public_base_url": db.os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
                    "tunnel_mode": "quick",  # quick | named
                    "tunnel_token": "",
                    "admin_password_hash": "", "admin_discord_id": "", "admin_discord_username": "",
                    "admin_totp_secret_enc": "", "admin_totp_pending_enc": "",
                    "admin_totp_last_step": "0", "admin_sessions_ver": "1",
                }
                # Discard legacy manual overrides before exposing the fixed quota table.
                conn.execute("""DELETE FROM system_settings WHERE key IN
                    ('carbon_tier1_max','neon_pro_tier1_max','pool_capacity_json',
                     'lottery_pool_safety_ratio','cluster_primary_node','migration_pool_safety_ratio_100_v1')""")
                conn.executemany("""UPDATE system_settings SET value=?,updated_at=?
                    WHERE key=? AND value<>?""", [(str(v), now, k, str(v)) for k, v in db.THRESHOLDS.items()])
                for k, v in default_settings.items():
                    conn.execute(
                        "INSERT OR IGNORE INTO system_settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (k, str(v), 0 if k.startswith("admin_") else now),
                    )
                self._migrate_role_gate_locked(conn, now)
                if "unit_tokens" not in lease_columns:
                    conn.execute("""UPDATE quota_grant_leases SET unit_tokens=CAST((
                        SELECT value FROM system_settings WHERE key=CASE WHEN bucket_id=?
                        THEN 'carbon_ticket_tokens' ELSE 'neon_pro_ticket_tokens' END) AS INTEGER)""", (CARBON,))
                conn.execute("""UPDATE system_settings SET value='TW|台湾',updated_at=?
                    WHERE key='mihomo_region_allow_keywords'
                    AND (instr(upper(value),'JP')>0 OR instr(value,'日本')>0)""", (now,))
                # Migrate only the verbatim shipped defaults. Preserve customized copy.
                conn.execute("UPDATE quota_tiers SET description=? WHERE id='default' AND description=?",
                             (tier_description, "社区服务器成员默认每日配额（太平洋时间 00:00 自动刷新）"))
                # Promote bootstrap settings on migration without replacing an operator's domain.
                for key in ("public_base_url", "discord_redirect_uri"):
                    configured = default_settings[key]
                    if not configured:
                        continue
                    current = conn.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()[0]
                    try:
                        hostname = db.urlsplit(current.strip()).hostname or ""
                    except ValueError:
                        continue
                    if not current.strip() or hostname.rstrip(".").endswith(".trycloudflare.com"):
                        conn.execute("UPDATE system_settings SET value=?, updated_at=? WHERE key=?",
                                     (configured, now, key))
                if db.os.getenv("CLOUDFLARE_TUNNEL_TOKEN", "").strip():
                    conn.execute(
                        "UPDATE system_settings SET value='named', updated_at=? "
                        "WHERE key='tunnel_mode' AND LOWER(TRIM(value)) IN ('', 'quick')", (now,),
                    )
                # Match historical defaults exactly so operator-written copy survives.
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? "
                    "WHERE key = 'site_title' AND value IN ("
                    "'Egg-Relay-ZY 公益发鸡蛋站', 'Egg-Relay-ZY 公益站', 'Egg-Relay-ZY', "
                    "'雲妈小锅饭', '云妈小锅饭', '云猫小锅饭')",
                    (DEFAULT_SITE_TITLE, now),
                )
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? "
                    "WHERE key = 'site_maintenance_message' AND value IN (?, ?)",
                    (
                        DEFAULT_MAINTENANCE_MESSAGE, now,
                        DEFAULT_MAINTENANCE_MESSAGE.replace(DEFAULT_SITE_TITLE, "雲妈小锅饭"),
                        DEFAULT_MAINTENANCE_MESSAGE.replace(DEFAULT_SITE_TITLE, "云妈小锅饭"),
                    ),
                )
                conn.execute(
                    "UPDATE system_settings SET value = '', updated_at = ? "
                    "WHERE key = 'site_announcement' AND ("
                    "value LIKE '欢迎来到雲妈小锅饭！%' OR "
                    "value LIKE '欢迎来到雲猫小锅饭！%' OR "
                    "value LIKE '欢迎来到公益站！%'"
                    ")",
                    (now,),
                )
                # Backfill official Odysseia guild ID and name when blank and purge invite links.
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? WHERE key = 'discord_allowed_guild_ids' AND TRIM(value) = ''",
                    ("1134557553011998840", now),
                )
                conn.execute(
                    "UPDATE system_settings SET value = '', updated_at = ? WHERE key = 'discord_guild_invite_url' AND value != ''",
                    (now,),
                )
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? WHERE key = 'discord_guild_name' AND value IN ('', '类脑服务器', '类脑')",
                    ("类脑ΟΔΥΣΣΕΙΑ", now),
                )
                for table in ("penalty_events", "penalty_appeals"):
                    self._ensure_columns(conn, table, [("uid", "TEXT")])
                    for row in conn.execute(f"SELECT * FROM {table} WHERE uid IS NULL OR uid=''").fetchall():
                        identity = [table, row["discord_id"], row["created_at"], row["id"]]
                        uid = db.hashlib.sha256(db._json_dumps(identity).encode()).hexdigest()
                        conn.execute(f"UPDATE {table} SET uid=? WHERE id=?", (uid, row["id"]))
                    conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_uid ON {table}(uid)")
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _ensure_columns(
        conn: sqlite3.Connection,
        table: str,
        columns: list[tuple[str, str]],
    ) -> None:
        existing = {
            str(row["name"])
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for col_name, col_def in columns:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")

    # ------------------------------------------------------------------ Hot Backup for Painless VPS Migration

    def hot_backup(self, dest_file: str | Path) -> Path:
        """Perform an online consistent SQLite backup safe under active traffic."""
        dst = db.Path(dest_file)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src_conn = self._connect()
            dst_conn = db.sqlite3.connect(str(dst))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
        return dst
