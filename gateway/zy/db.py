"""Unified SQLite persistence & quota/key/Discord/log engine for Yunma-Kitchen.

All persistent state lives under `<EGG_DATA_DIR>/gateway/egg_relay.db` (default `./data/gateway/egg_relay.db`)
so backup and VPS migration (Altare -> GitHub Student Pack DigitalOcean/Azure) is a single archive.
"""

from __future__ import annotations

import hashlib
import hmac
import random
from fnmatch import fnmatchcase
import math
import re
import json
import os
import secrets
import sqlite3
import threading
from collections import Counter
from contextlib import closing
import uuid
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .peer_sync import PeerConfig, PeerSync
from .buckets import (
    DEFAULT_MODEL_BUCKETS,
    APPROVED_GOOGLE_MODELS,
    MODEL_RETIRED_MESSAGE,
    is_retired_ai_studio_model,
    LEGACY_BUCKET_TO_PG_ID,
    canonicalize_bucket_id,
    is_google_family_model,
    is_model_allowed,
    normalize_base_model,
    resolve_bucket,
)
from .lottery_engine import (
    DEFAULT_FALLBACK_DAILY_POOLS,
    DEFAULT_PENALTY_FACTOR,
    DEFAULT_PITY_MULTIPLIER,
    DEFAULT_POOL_SAFETY_RATIO,
    DEFAULT_WEIGHT_ALPHA,
    DEFAULT_WINDOW_MINUTES,
    DEFAULT_WINDOW_TIMES_BJT,
    FREEZE_PENALTY_STACKS,
    JUNK_STRIKE_LIMIT,
    WASTE_THRESHOLD_RATIO,
    WindowSlot,
    build_daily_schedule,
    compute_applicant_weight,
    estimate_bucket_win_probabilities,
    simulate_single_candidate_prob,
    title_badge,
    inspect_request_for_junk,
    run_weighted_bucket_draw,
)
from .rate_limit import SlidingWindowRateLimiter
from .time_utils import bjt_now, next_pt_midnight_ts, next_reset_bjt_hm, pt_date_key, quota_clock, seconds_until_pt_midnight
from .token_crypto import decrypt_secret, encrypt_secret
from .ua_security import (
    DEFAULT_UA_ALLOWLIST,
    DEFAULT_UA_DENYLIST,
    UAVerdict,
     VALID_UA_MODES,
    evaluate_user_agent,
    normalize_ua,
    parse_ua_patterns,
    serialize_ua_patterns,
)

UNLIMITED = -1
_REPO_ROOT = Path(__file__).resolve().parents[2]


def get_data_dir() -> Path:
    raw = (os.getenv("EGG_DATA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return _REPO_ROOT / "data"


def default_db_path() -> Path:
    raw = (os.getenv("GATEWAY_DB_PATH") or "").strip()
    if raw:
        return Path(raw)
    return get_data_dir() / "gateway" / "egg_relay.db"


def compute_key_id(api_key: str) -> str:
    raw = (api_key or "").strip()
    if not raw:
        return ""
    if not raw.startswith("sk-"):
        raw = "sk-" + raw
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def normalize_api_key(api_key: str) -> str:
    raw = (api_key or "").strip()
    if not raw:
        return ""
    return raw if raw.startswith("sk-") else f"sk-{raw}"


def mask_api_key(api_key: str) -> str:
    full = normalize_api_key(api_key)
    if len(full) <= 12:
        return "sk-****"
    return f"{full[:7]}****{full[-4:]}"


def _json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


@dataclass
class QuotaReservation:
    subject_id: str
    pt_date: str
    bucket_id: str
    key_row_id: int
    key_id: str
    key_name: str
    discord_id: str | None
    save_payload: bool
    allow_web_search: bool
    allowed_account_tiers: list[str]
    model: str
    used_before: int
    limit: int
    grant_id: int | None = None
    client_ua: str = ""
    client_ip: str = ""
    ua_flagged: bool = False
    committed: bool = False
    released: bool = False


@dataclass
class AccessDecision:
    allowed: bool
    status_code: int = 200
    error_type: str = ""
    message: str = ""
    retry_after: int = 0
    bucket_id: str = "other"
    used: int = 0
    limit: int = UNLIMITED
    ua_flagged: bool = False
    key_row: dict[str, Any] | None = None
    policy: dict[str, Any] = field(default_factory=dict)
    reservation: QuotaReservation | None = None


class ZyStore:
    """Thread-safe SQLite store with concurrency-safe quota reservations."""

    def __init__(self, db_path: str | Path | None = None, *, peer_config: PeerConfig | None = None,
                 data_dir: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self._lock = threading.RLock()
        self._inflight: dict[tuple[str, str, str], int] = {}
        self._inflight_total: dict[tuple[str, str], int] = {}
        self._inflight_lifetime: dict[int, int] = {}
        self._inflight_grants: dict[int, int] = {}
        self._last_audited_pt_date: str = ""
        self._last_metrics_prune = -math.inf
        self.rpm_limiter = SlidingWindowRateLimiter(window_seconds=60.0)
        self.peer = PeerSync(self, data_dir or get_data_dir(), peer_config)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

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
                        updated_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS admin_auth_nonces (
                        nonce TEXT PRIMARY KEY, expires_at REAL NOT NULL, updated_at REAL NOT NULL
                    );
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

                    CREATE TABLE IF NOT EXISTS lottery_arena_events (
                        event_id TEXT PRIMARY KEY, pt_date TEXT NOT NULL, window_idx INTEGER NOT NULL,
                        discord_id TEXT NOT NULL, kind TEXT NOT NULL, bucket_id TEXT NOT NULL DEFAULT '',
                        from_bucket_id TEXT NOT NULL DEFAULT '', requested_quota INTEGER NOT NULL DEFAULT 0,
                        prev_quota INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_arena_events_ts ON lottery_arena_events(created_at DESC);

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
                now = time.time()

                # Idempotent column migrations for existing deployments
                self._ensure_columns(conn, "vps_metrics_history", [("cpu_quota_percent", "INTEGER NOT NULL DEFAULT 100")])
                self._ensure_columns(conn, "quota_grants", [("easter_egg_quota", "INTEGER NOT NULL DEFAULT 0")])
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
                # Grant existing pre-migration Discord users an initial 7-day activation lease
                conn.execute(
                    "UPDATE discord_users SET activated_at = ?, activated_until = ? WHERE activated_until <= 0",
                    (now, now + 7 * 86400.0),
                )
                # Clean up retired/removed buckets (Argon/4A, Pro, Flash, Veo, Image, Gemma)
                for retired_id in ("Argon", "Pro", "Flash", "Veo", "Image", "Gemma"):
                    conn.execute("DELETE FROM model_buckets WHERE id = ?", (retired_id,))

                # Seamlessly migrate legacy 7-series buckets & live user records to GGGateway 1:1 pg-* model entries
                for legacy_low, pg_id in LEGACY_BUCKET_TO_PG_ID.items():
                    old_rows = conn.execute(
                        "SELECT * FROM model_buckets WHERE LOWER(id) = ?", (legacy_low,)
                    ).fetchall()
                    for orow in old_rows:
                        old_id = str(orow["id"])
                        if old_id == pg_id:
                            continue
                        # Preserve admin custom pool override if set on the legacy row
                        ov_val = int(orow["daily_pool_override"] if "daily_pool_override" in orow.keys() else -1)
                        target_spec = next((b for b in DEFAULT_MODEL_BUCKETS if b["id"] == pg_id), None)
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
                                    _json_dumps(target_spec["match_patterns"]),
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

                # Include grants whose bucket was already deleted on another node.
                historical_ids = conn.execute(
                    "SELECT id FROM model_buckets UNION SELECT DISTINCT bucket_id FROM quota_grants"
                ).fetchall()
                for (bid,) in historical_ids:
                    if str(bid).lower() != "flash-lite" and not is_retired_ai_studio_model(bid):
                        continue
                    conn.execute(
                        """UPDATE quota_grants SET audit_status='exempt_retired', updated_at=?,
                           status=CASE WHEN status='active' THEN 'expired' ELSE status END
                           WHERE bucket_id=? AND audit_status != 'exempt_retired'""",
                        (now, bid),
                    )
                    conn.execute("DELETE FROM model_buckets WHERE id=?", (bid,))

                for b in DEFAULT_MODEL_BUCKETS:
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
                            _json_dumps(b["match_patterns"]),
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
                        (int(b.get("sort_order", 100)), _json_dumps(b["match_patterns"]), b["id"]),
                    )
                # Seed default Discord charity tier
                tier_description = "社区服务器成员默认每日配额（北京时间 15:00 或 16:00 自动刷新）"
                default_bucket_map = {
                    b["id"]: int(b["default_daily_limit"]) for b in DEFAULT_MODEL_BUCKETS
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
                        UNLIMITED,
                        _json_dumps(default_bucket_map),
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
                    cur_bmap = _json_loads(trow["bucket_limits_json"], {})
                    changed_bmap = False
                    for bk in ("Image", "Gemma", "4C", "4N", "4He", "4H", "3.1-Pro", "3.8-Flash", "Flash-Lite"):
                        if bk in cur_bmap:
                            old_v = cur_bmap.pop(bk, None)
                            mapped_pg = LEGACY_BUCKET_TO_PG_ID.get(bk.lower())
                            if mapped_pg and mapped_pg not in cur_bmap and isinstance(old_v, int):
                                cur_bmap[mapped_pg] = old_v
                            changed_bmap = True
                    for bk, bv in default_bucket_map.items():
                        if bk not in cur_bmap:
                            cur_bmap[bk] = bv
                            changed_bmap = True
                    if changed_bmap:
                        conn.execute(
                            "UPDATE quota_tiers SET bucket_limits_json=?, updated_at=? WHERE id='default'",
                            (_json_dumps(cur_bmap), now),
                        )
                default_settings = {
                    "site_title": "雲妈小锅饭",
                    "gate_subtitle": "",
                    "site_announcement": "欢迎来到雲妈小锅饭！请通过 Discord 验证目标服务器成员身份领取专属 Key，每日北京时间 15:00 或 16:00 自动刷新。",
                    "site_maintenance_closed": os.getenv("SITE_MAINTENANCE_CLOSED", "0"),
                    "site_maintenance_message": "雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！",
                    "discord_client_id": os.getenv("DISCORD_CLIENT_ID", ""),
                    "discord_client_secret": os.getenv("DISCORD_CLIENT_SECRET", ""),
                    "discord_redirect_uri": os.getenv("DISCORD_REDIRECT_URI", "").strip(),
                    "discord_allowed_guild_ids": os.getenv("DISCORD_ALLOWED_GUILD_IDS", "1134557553011998840"),
                    "discord_required_role_ids": os.getenv("DISCORD_REQUIRED_ROLE_IDS", ""),
                    "discord_blocked_role_ids": os.getenv("DISCORD_BLOCKED_ROLE_IDS", ""),
                    "discord_guild_name": os.getenv("DISCORD_GUILD_NAME", "类脑ΟΔΥΣΣΕΙΑ"),
                    "discord_guild_invite_url": "",
                    "discord_auth_mode": "oauth_guild",  # oauth_guild (zero-Bot guilds.members.read) | bot_role
                    "discord_bot_token": "",  # optional Bot token
                    "portal_activation_days": os.getenv("PORTAL_ACTIVATION_DAYS", "7"),
                    "discord_reverify_hours": os.getenv("DISCORD_REVERIFY_HOURS", "24"),
                    "lottery_mode_enabled": os.getenv("LOTTERY_MODE_ENABLED", "1"),
                    "lottery_window_times_bjt": os.getenv("LOTTERY_WINDOW_TIMES_BJT", DEFAULT_WINDOW_TIMES_BJT),
                    "lottery_window_minutes": os.getenv("LOTTERY_WINDOW_MINUTES", str(DEFAULT_WINDOW_MINUTES)),
                    "lottery_pool_safety_ratio": os.getenv("LOTTERY_POOL_SAFETY_RATIO", str(DEFAULT_POOL_SAFETY_RATIO)),
                    "lottery_weight_alpha": os.getenv("LOTTERY_WEIGHT_ALPHA", str(DEFAULT_WEIGHT_ALPHA)),
                    "lottery_pity_multiplier": os.getenv("LOTTERY_PITY_MULTIPLIER", str(DEFAULT_PITY_MULTIPLIER)),
                    "lottery_penalty_factor": os.getenv("LOTTERY_PENALTY_FACTOR", str(DEFAULT_PENALTY_FACTOR)),
                    "upstream_bucket_caps_json": "",
                    "ua_filter_mode": os.getenv("UA_FILTER_MODE", "audit"),
                    "ua_denylist_patterns": serialize_ua_patterns(DEFAULT_UA_DENYLIST),
                    "ua_allowlist_patterns": serialize_ua_patterns(DEFAULT_UA_ALLOWLIST),
                    "global_save_payload": "0",  # privacy-first default OFF
                    "mihomo_subscription_url": "",
                    "mihomo_proxy_enabled": "1",
                    "mihomo_selected_node": "",
                    "mihomo_auto_url_test": "0",
                    "public_base_url": os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
                    "tunnel_mode": "quick",  # quick | named
                    "tunnel_token": "",
                    "admin_password_hash": "", "admin_discord_id": "", "admin_discord_username": "",
                    "admin_totp_secret_enc": "", "admin_totp_pending_enc": "",
                    "admin_totp_last_step": "0", "admin_sessions_ver": "1",
                }
                for k, v in default_settings.items():
                    conn.execute(
                        "INSERT OR IGNORE INTO system_settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (k, str(v), 0 if self.peer.enabled or k.startswith("admin_") else now),
                    )
                migrated = conn.execute("""
                    INSERT OR IGNORE INTO system_settings (key, value, updated_at)
                    VALUES ('migration_pool_safety_ratio_100_v1', '1', 0)
                """).rowcount
                env_ratio = os.getenv("LOTTERY_POOL_SAFETY_RATIO", "").strip()
                if migrated and (not env_ratio or re.fullmatch(r"1(?:[.]0*)?", env_ratio)):
                    conn.execute("""
                        UPDATE system_settings SET value='1.0', updated_at=?
                        WHERE key='lottery_pool_safety_ratio' AND TRIM(value) IN ('0.85','0.850')
                    """, (now,))
                # Migrate only the verbatim shipped defaults. Preserve customized copy.
                conn.execute("UPDATE quota_tiers SET description=? WHERE id='default' AND description=?",
                             (tier_description, "社区服务器成员默认每日配额（太平洋时间 00:00 自动刷新）"))
                conn.execute("UPDATE system_settings SET value=? WHERE key='site_announcement' AND value=?",
                             (default_settings["site_announcement"],
                              "欢迎来到雲妈小锅饭！请通过 Discord 验证目标服务器成员身份领取专属 Key，每日太平洋时间 00:00 自动刷新。"))
                # Promote bootstrap settings on migration without replacing an operator's domain.
                for key in ("public_base_url", "discord_redirect_uri"):
                    configured = default_settings[key]
                    if not configured:
                        continue
                    current = conn.execute("SELECT value FROM system_settings WHERE key=?", (key,)).fetchone()[0]
                    try:
                        hostname = urlsplit(current.strip()).hostname or ""
                    except ValueError:
                        continue
                    if not current.strip() or hostname.rstrip(".").endswith(".trycloudflare.com"):
                        conn.execute("UPDATE system_settings SET value=?, updated_at=? WHERE key=?",
                                     (configured, now, key))
                if os.getenv("CLOUDFLARE_TUNNEL_TOKEN", "").strip():
                    conn.execute(
                        "UPDATE system_settings SET value='named', updated_at=? "
                        "WHERE key='tunnel_mode' AND LOWER(TRIM(value)) IN ('', 'quick')", (now,),
                    )
                # Only migrate historical default titles. Preserve custom site names.
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? WHERE key = 'site_title' AND value IN ('Egg-Relay-ZY 公益发鸡蛋站', 'Egg-Relay-ZY 公益站', 'Egg-Relay-ZY')",
                    ("雲妈小锅饭", now),
                )
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? WHERE key = 'site_announcement' AND value LIKE '欢迎来到公益站！%'",
                    (default_settings["site_announcement"], now),
                )
                # Backfill official Odysseia (类脑ΟΔΥΣΣΕΙΑ) guild ID & name when blank; strictly purge invite links & default gate subtitle
                conn.execute(
                    "UPDATE system_settings SET value = ?, updated_at = ? WHERE key = 'discord_allowed_guild_ids' AND TRIM(value) = ''",
                    ("1134557553011998840", now),
                )
                conn.execute(
                    "UPDATE system_settings SET value = '', updated_at = ? WHERE key = 'discord_guild_invite_url' AND value != ''",
                    (now,),
                )
                conn.execute(
                    "UPDATE system_settings SET value = '', updated_at = ? WHERE key = 'gate_subtitle' AND value = '类脑社区专属公益酒馆反代 · 验证成员身份后即可开饭'",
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
                        uid = hashlib.sha256(_json_dumps(identity).encode()).hexdigest()
                        conn.execute(f"UPDATE {table} SET uid=? WHERE id=?", (uid, row["id"]))
                    conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_uid ON {table}(uid)")
                self.peer.seed(conn)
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

    # ------------------------------------------------------------------ Settings

    def is_nonce_consumed(self, scope: str, nonce: str) -> bool:
        if not scope or not nonce:
            return True
        now = time.time()
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM admin_auth_nonces WHERE nonce=? AND expires_at>?",
                (f"{scope}:{nonce}", now),
            ).fetchone()
            return row is not None

    def consume_once_nonce(self, scope: str, nonce: str, exp: float) -> bool:
        if not scope or not nonce or not math.isfinite(exp):
            return False
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            if exp <= now:
                return False
            conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (now,))
            return bool(conn.execute("INSERT OR IGNORE INTO admin_auth_nonces VALUES(?,?,?)",
                                     (f"{scope}:{nonce}", exp, now)).rowcount)

    _METRICS = ("cpu_quota_percent", "cpu_percent", "mem_used_mb", "mem_total_mb", "mem_percent", "disk_used_gb",
                "disk_total_gb", "disk_percent", "net_rx_kbps", "net_tx_kbps")

    @classmethod
    def merge_vps_rows(cls, conn, rows):
        fields = (*cls._METRICS, "req_ok", "req_err", "updated_at")
        columns = ("node_id", "ts", *fields)
        assignments = ",".join(f"{key}=excluded.{key}" for key in fields)
        conn.executemany(f"""INSERT INTO vps_metrics_history ({','.join(columns)})
            VALUES ({','.join(':'+key for key in columns)})
            ON CONFLICT(node_id,ts) DO UPDATE SET {assignments}
            WHERE excluded.updated_at>vps_metrics_history.updated_at""",
            ({"cpu_quota_percent": 100, **row} for row in rows))

    def record_vps_metrics_sample(self, node_id: str, vps: dict, *, ts: int | None = None,
                                  now: float | None = None) -> None:
        stamp = time.time() if now is None else now
        minute = int((stamp if ts is None else ts) // 60) * 60
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            counts = {bucket: (ok, err) for bucket, ok, err in conn.execute("""
                SELECT CAST(ts/60 AS INTEGER)*60,
                       COUNT(*) FILTER (WHERE status_code>=200 AND status_code<400),
                       COUNT(*) FILTER (WHERE status_code>=400 OR status_code<=0)
                FROM request_logs WHERE ts>=? AND ts<? GROUP BY 1
            """, (minute-60, minute+60))}
            row = {key: vps.get(key) or 0 for key in self._METRICS}
            row["cpu_quota_percent"] = vps.get("cpu_quota_percent") or 100
            ok, err = counts.get(minute, (0, 0))
            row.update(node_id=node_id, ts=minute, req_ok=ok, req_err=err, updated_at=stamp)
            self.merge_vps_rows(conn, [row])
            # The last sample was taken before the end of its minute.
            if ts is None and minute-60 in counts:
                conn.execute("""UPDATE vps_metrics_history SET req_ok=?,req_err=?,updated_at=?
                    WHERE node_id=? AND ts=? AND updated_at<?""",
                    (*counts[minute-60], stamp, node_id, minute-60, stamp))
            if stamp - self._last_metrics_prune >= 600:
                conn.execute("DELETE FROM vps_metrics_history WHERE ts<?", (int(stamp)-7*86400,))
                self._last_metrics_prune = stamp

    def latest_vps_metrics(self, *, remote=False):
        op = "!=" if remote else "="
        with closing(self._connect()) as conn:
            row = conn.execute(f"SELECT * FROM vps_metrics_history WHERE node_id{op}? ORDER BY ts DESC LIMIT 1",
                               (self.peer.config.node_id,)).fetchone()
            return dict(row) if row else {}

    def query_vps_metrics_history(self, range_key: str = "24h", *, now: float | None = None) -> dict:
        ranges = {"1h": (3600, 60), "24h": (86400, 900), "7d": (7*86400, 7200)}
        if range_key not in ranges:
            range_key = "24h"
        span, step = ranges[range_key]
        end = int(time.time() if now is None else now)
        averages = ",".join(f"AVG({key}) AS {key}" for key in self._METRICS)
        series = {}
        with closing(self._connect()) as conn:
            quota_map = dict(conn.execute("""SELECT v.node_id,v.cpu_quota_percent
                FROM vps_metrics_history v JOIN (SELECT node_id, MAX(ts) ts FROM vps_metrics_history
                WHERE ts>? AND ts<=? GROUP BY node_id) latest USING(node_id,ts)""", (end-span, end)))
            for row in conn.execute(f"""SELECT node_id, ts - ts % ? AS bucket, {averages},
                MAX(cpu_percent) AS cpu_peak, SUM(req_ok) AS req_ok, SUM(req_err) AS req_err
                FROM vps_metrics_history WHERE ts>? AND ts<=?
                GROUP BY node_id, bucket ORDER BY node_id, bucket""", (step, end-span, end)):
                point = dict(row)
                point["ts"] = point.pop("bucket")
                series.setdefault(point.pop("node_id"), []).append(point)
        return {"ok": True, "range": range_key, "retention_days": 7,
                "current_node": self.peer.config.node_id, "quota_map": quota_map, "series": series}

    def admin_state(self) -> dict[str, str]:
        with closing(self._connect()) as conn:
            return dict(conn.execute("SELECT key,value FROM system_settings WHERE key GLOB 'admin_*' "
                                     "UNION ALL SELECT 'has_passkey', CAST(EXISTS(SELECT 1 FROM admin_passkeys) AS TEXT)"))

    def is_admin_2fa_active(self) -> bool:
        state = self.admin_state()
        return bool(state.get("admin_totp_secret_enc", "").strip()) or state["has_passkey"] == "1"

    def list_admin_passkeys(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT id,name,alg,sign_count,transports_json,created_at,last_used_at,updated_at "
                                "FROM admin_passkeys ORDER BY created_at")
            result = [dict(row) for row in rows]
            for key in result:
                key["transports"] = json.loads(key.pop("transports_json"))
            return result

    def get_admin_passkey(self, cred_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM admin_passkeys WHERE id=?", (cred_id,)).fetchone()
            return dict(row) if row else None

    def admin_change(self, ver: int, updates: dict[str, str] | None = None, *, bump=False,
                     ticket=None, pre_ticket=None, otp=None, add_key=None, remove_key=None, assertion=None) -> int:
        """Commit a verified operation with its replay guards under the same writer lock."""
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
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
        now = time.time()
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

    # ------------------------------------------------------------------ Model Buckets

    def list_buckets(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM model_buckets ORDER BY sort_order ASC, id ASC"
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "display_name": r["display_name"],
                        "match_patterns": _json_loads(r["match_patterns_json"], []),
                        "default_daily_limit": int(r["default_daily_limit"]),
                        "min_claim": int(r["min_claim"]),
                        "max_claim": int(r["max_claim"]),
                        "daily_pool_override": int(r["daily_pool_override"]),
                        "enabled": bool(r["enabled"]),
                        "sort_order": int(r["sort_order"]),
                        "updated_at": float(r["updated_at"]),
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def upsert_bucket(
        self,
        bucket_id: str,
        *,
        display_name: str | None = None,
        match_patterns: list[str] | None = None,
        default_daily_limit: int | None = None,
        min_claim: int | None = None,
        max_claim: int | None = None,
        daily_pool_override: int | None = None,
        enabled: bool | None = None,
        sort_order: int | None = None,
    ) -> dict[str, Any]:
        bid = canonicalize_bucket_id(bucket_id)
        if not bid:
            raise ValueError("bucket_id cannot be empty")
        if is_retired_ai_studio_model(bid):
            raise ValueError(MODEL_RETIRED_MESSAGE)
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM model_buckets WHERE id = ?", (bid,)
                ).fetchone()
                d_name = (
                    display_name
                    if display_name is not None
                    else (existing["display_name"] if existing else bid)
                )
                base_norm = normalize_base_model(bid)
                default_pats = sorted({p for p in (bid.lower(), base_norm) if p})
                patterns = (
                    [str(p).strip() for p in match_patterns if str(p).strip()]
                    if match_patterns is not None
                    else (_json_loads(existing["match_patterns_json"], []) if existing else default_pats)
                )
                limit_val = (
                    int(default_daily_limit)
                    if default_daily_limit is not None
                    else (int(existing["default_daily_limit"]) if existing else 25)
                )
                is_high_tier_model = bid in (
                    "pg-gemini-4-carbon",
                    "pg-gemini-4-neon",
                    "pg-gemini-3.1-pro-preview",
                )
                default_min = 10 if is_high_tier_model else 30
                default_max = 30 if is_high_tier_model else 50
                min_c = (
                    max(1, int(min_claim))
                    if min_claim is not None
                    else (int(existing["min_claim"]) if existing else default_min)
                )
                max_c = (
                    max(min_c, int(max_claim))
                    if max_claim is not None
                    else max(min_c, int(existing["max_claim"]) if existing else default_max)
                )
                pool_ov = (
                    int(daily_pool_override)
                    if daily_pool_override is not None
                    else (int(existing["daily_pool_override"]) if existing else -1)
                )
                en_val = (
                    (1 if enabled else 0)
                    if enabled is not None
                    else (int(existing["enabled"]) if existing else 1)
                )
                order_val = (
                    int(sort_order)
                    if sort_order is not None
                    else (int(existing["sort_order"]) if existing else 100)
                )
                conn.execute(
                    """
                    INSERT INTO model_buckets
                    (id, display_name, match_patterns_json, default_daily_limit, min_claim, max_claim,
                     daily_pool_override, enabled, sort_order, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        display_name=excluded.display_name,
                        match_patterns_json=excluded.match_patterns_json,
                        default_daily_limit=excluded.default_daily_limit,
                        min_claim=excluded.min_claim,
                        max_claim=excluded.max_claim,
                        daily_pool_override=excluded.daily_pool_override,
                        enabled=excluded.enabled,
                        sort_order=excluded.sort_order,
                        updated_at=excluded.updated_at
                    """,
                    (bid, d_name, _json_dumps(patterns), limit_val, min_c, max_c, pool_ov, en_val, order_val, now),
                )
                # Keep default tier synced when its bucket limit wasn't explicitly removed
                trow = conn.execute(
                    "SELECT bucket_limits_json FROM quota_tiers WHERE id = 'default'"
                ).fetchone()
                if trow is not None and default_daily_limit is not None:
                    bmap = _json_loads(trow["bucket_limits_json"], {})
                    bmap[bid] = limit_val
                    conn.execute(
                        "UPDATE quota_tiers SET bucket_limits_json=?, updated_at=? WHERE id='default'",
                        (_json_dumps(bmap), now),
                    )
                conn.commit()
            finally:
                conn.close()
        return next(b for b in self.list_buckets() if b["id"] == bid)

    def delete_bucket(self, bucket_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM model_buckets WHERE id = ?", (bucket_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # ------------------------------------------------------------------ Quota Tiers

    def _row_to_tier(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": r["id"],
            "name": r["name"],
            "description": r["description"],
            "daily_total_limit": int(r["daily_total_limit"]),
            "bucket_limits": _json_loads(r["bucket_limits_json"], {}),
            "fallback_bucket_limit": int(r["fallback_bucket_limit"]),
            "rpm_limit": int(r["rpm_limit"]),
            "allowed_models": _json_loads(r["allowed_models_json"], []),
            "allowed_account_tiers": _json_loads(r["allowed_account_tiers_json"], []),
            "discord_role_id": r["discord_role_id"],
            "priority": int(r["priority"]),
            "updated_at": float(r["updated_at"]),
        }

    def list_tiers(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM quota_tiers ORDER BY priority ASC, id ASC"
                ).fetchall()
                return [self._row_to_tier(r) for r in rows]
            finally:
                conn.close()

    def get_tier(self, tier_id: str) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute(
                    "SELECT * FROM quota_tiers WHERE id = ?", (tier_id,)
                ).fetchone()
                if r is None:
                    r = conn.execute(
                        "SELECT * FROM quota_tiers WHERE id = 'default'"
                    ).fetchone()
                assert r is not None
                return self._row_to_tier(r)
            finally:
                conn.close()

    def upsert_tier(self, tier_id: str, data: dict[str, Any]) -> dict[str, Any]:
        tid = str(tier_id).strip()
        if not tid:
            raise ValueError("tier_id required")
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM quota_tiers WHERE id = ?", (tid,)
                ).fetchone()
                cur = self._row_to_tier(existing) if existing else {
                    "name": tid,
                    "description": "",
                    "daily_total_limit": UNLIMITED,
                    "bucket_limits": {"4C": 25, "4N": 25, "4H": 25},
                    "fallback_bucket_limit": 25,
                    "rpm_limit": 10,
                    "allowed_models": [],
                    "allowed_account_tiers": [],
                    "discord_role_id": None,
                    "priority": 100,
                }
                for field_name in (
                    "name",
                    "description",
                    "daily_total_limit",
                    "bucket_limits",
                    "fallback_bucket_limit",
                    "rpm_limit",
                    "allowed_models",
                    "allowed_account_tiers",
                    "discord_role_id",
                    "priority",
                ):
                    if field_name in data and data[field_name] is not None:
                        cur[field_name] = data[field_name]
                conn.execute(
                    """
                    INSERT INTO quota_tiers
                    (id, name, description, daily_total_limit, bucket_limits_json, fallback_bucket_limit,
                     rpm_limit, allowed_models_json, allowed_account_tiers_json, discord_role_id, priority, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name,
                        description=excluded.description,
                        daily_total_limit=excluded.daily_total_limit,
                        bucket_limits_json=excluded.bucket_limits_json,
                        fallback_bucket_limit=excluded.fallback_bucket_limit,
                        rpm_limit=excluded.rpm_limit,
                        allowed_models_json=excluded.allowed_models_json,
                        allowed_account_tiers_json=excluded.allowed_account_tiers_json,
                        discord_role_id=excluded.discord_role_id,
                        priority=excluded.priority,
                        updated_at=excluded.updated_at
                    """,
                    (
                        tid,
                        str(cur["name"]),
                        str(cur["description"]),
                        int(cur["daily_total_limit"]),
                        _json_dumps(cur["bucket_limits"]),
                        int(cur["fallback_bucket_limit"]),
                        int(cur["rpm_limit"]),
                        _json_dumps(cur["allowed_models"]),
                        _json_dumps(cur["allowed_account_tiers"]),
                        cur["discord_role_id"] or None,
                        int(cur["priority"]),
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_tier(tid)

    # ------------------------------------------------------------------ Discord Users & Keys

    def get_activation_cycle_days(self) -> int:
        raw = (self.get_setting("portal_activation_days", "7") or "7").strip()
        try:
            return max(0, int(float(raw)))
        except ValueError:
            return 7

    def build_activation_snapshot(
        self,
        user: dict[str, Any],
        *,
        now: float | None = None,
        cycle_days: int | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        days = self.get_activation_cycle_days() if cycle_days is None else max(0, int(cycle_days))
        required = days > 0
        act_at = float(user.get("activated_at") or 0.0)
        act_until = float(user.get("activated_until") or 0.0)
        if not required:
            return {
                "required": False,
                "active": True,
                "cycle_days": 0,
                "activated_at": act_at,
                "activated_until": act_until,
                "remaining_seconds": UNLIMITED,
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
        ts = time.time() if now is None else float(now)
        days = self.get_activation_cycle_days() if cycle_days is None else max(0, int(cycle_days))
        act_until = float(r["activated_until"] or 0.0)
        act_active = True if days <= 0 else (act_until > ts)
        return {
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
            "roles": _json_loads(r["roles_json"], []),
            "custom_total_limit": r["custom_total_limit"],
            "custom_bucket_limits": _json_loads(r["custom_bucket_limits_json"], None)
            if r["custom_bucket_limits_json"] is not None
            else None,
            "custom_rpm_limit": r["custom_rpm_limit"],
            "is_banned": bool(r["is_banned"]),
            "ban_reason": r["ban_reason"],
            "banned_at": float(r["updated_at"]) if r["is_banned"] else 0.0,
            "note": r["note"],
            "recent_uas": _json_loads(r["recent_uas_json"], []),
            "ua_flag_count": int(r["ua_flag_count"] or 0),
            "last_flagged_ua": str(r["last_flagged_ua"] or ""),
            "penalty_stacks": int(r["penalty_stacks"] or 0),
            "application_frozen": bool(r["application_frozen"] or int(r["penalty_stacks"] or 0) >= FREEZE_PENALTY_STACKS),
            "freeze_reason": str(r["freeze_reason"] or ""),
            "daily_loss_streak": int(r["daily_loss_streak"] or 0)
            if str(r["loss_streak_date"] or "") == pt_date_key(ts)
            else 0,
            "created_at": float(r["created_at"]),
            "updated_at": float(r["updated_at"]),
        }

    def _row_to_key(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "key_value": r["key_value"],
            "key_preview": mask_api_key(r["key_value"]),
            "key_id": r["key_id"],
            "owner_type": r["owner_type"],
            "discord_id": r["discord_id"],
            "name": r["name"],
            "enabled": bool(r["enabled"]),
            "allow_web_search": bool(r["allow_web_search"]),
            "expires_at": float(r["expires_at"]) if r["expires_at"] is not None else None,
            "total_limit": int(r["total_limit"]),
            "total_used": int(r["total_used"]),
            "daily_total_override": r["daily_total_override"],
            "bucket_limits_override": _json_loads(r["bucket_limits_override_json"], None)
            if r["bucket_limits_override_json"] is not None
            else None,
            "rpm_override": r["rpm_override"],
            "allowed_models": _json_loads(r["allowed_models_json"], []),
            "allowed_account_tiers": _json_loads(r["allowed_account_tiers_json"], []),
            "save_payload": bool(r["save_payload"]),
            "created_at": float(r["created_at"]),
            "updated_at": float(r["updated_at"]),
        }

    def _generate_key_value(self, prefix: str = "sk-egg-") -> str:
        return f"{prefix}{secrets.token_hex(20)}"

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
        now = time.time()
        display = (global_name or username or did).strip()
        cycle_days = self.get_activation_cycle_days()
        lease_span = max(1, cycle_days if cycle_days > 0 else 7) * 86400.0
        aad = f"discord:{did}"
        acc_enc = encrypt_secret(access_token, aad=aad) if access_token else ""
        ref_enc = encrypt_secret(refresh_token, aad=aad) if refresh_token else ""

        with self._lock:
            conn = self._connect()
            try:
                existing_user = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                if existing_user is None:
                    tier_id = resolved_tier_id or "default"
                    act_at = now if activate_lease else 0.0
                    act_until = (now + lease_span) if activate_lease else 0.0
                    conn.execute(
                        """
                        INSERT INTO discord_users
                        (discord_id, username, global_name, avatar, guild_id, guild_verified_at,
                         guild_status, revoke_reason, session_ver, activated_at, activated_until,
                         reverify_backoff_until, oauth_access_token_enc, oauth_refresh_token_enc,
                         oauth_token_expires_at, tier_id, roles_json, is_banned, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'active', '', 1, ?, ?, 0, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            did,
                            username,
                            global_name or username,
                            avatar,
                            guild_id,
                            now,
                            act_at,
                            act_until,
                            acc_enc,
                            ref_enc,
                            float(token_expires_at or 0.0),
                            tier_id,
                            _json_dumps(roles or []),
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
                        _json_dumps(roles)
                        if roles is not None
                        else existing_user["roles_json"]
                    )
                    act_at = now if activate_lease else float(existing_user["activated_at"] or 0.0)
                    act_until = (
                        max(float(existing_user["activated_until"] or 0.0), now + lease_span)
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
                            global_name or username,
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

                key_row = conn.execute(
                    "SELECT * FROM api_keys WHERE owner_type='discord' AND discord_id=? ORDER BY id ASC LIMIT 1",
                    (did,),
                ).fetchone()
                if key_row is None:
                    kv = self._generate_key_value("sk-egg-")
                    kid = compute_key_id(kv)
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
        """Extend a Discord user's portal activation lease by 1 full cycle."""
        did = str(discord_id).strip()
        ts = time.time() if now is None else float(now)
        cycle_days = self.get_activation_cycle_days()
        lease_span = max(1, cycle_days if cycle_days > 0 else 7) * 86400.0
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    UPDATE discord_users
                    SET activated_at=?, activated_until=?, guild_status='active', revoke_reason='', updated_at=?
                    WHERE discord_id=?
                    """,
                    (ts, ts + lease_span, ts, did),
                )
                conn.commit()
                if cur.rowcount <= 0:
                    return None
                row = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                return self._row_to_discord_user(row, now=ts, cycle_days=cycle_days) if row else None
            finally:
                conn.close()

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
        acc_enc = encrypt_secret(access_token, aad=aad) if access_token else ""
        ref_enc = encrypt_secret(refresh_token, aad=aad) if refresh_token else ""
        now = time.time()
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
                acc = decrypt_secret(row["oauth_access_token_enc"], aad=aad) or ""
                ref = decrypt_secret(row["oauth_refresh_token_enc"], aad=aad) or ""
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
    ) -> dict[str, Any] | None:
        did = str(discord_id).strip()
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                if existing is None:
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
                        _json_dumps(roles),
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
        status = "revoked" if guild_status == "revoked" else "active"
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                if clear_tokens:
                    conn.execute(
                        """
                        UPDATE discord_users
                        SET guild_status=?, revoke_reason=?,
                            session_ver = CASE WHEN ? = 'revoked' THEN session_ver + 1 ELSE session_ver END,
                            oauth_access_token_enc='', oauth_refresh_token_enc='', oauth_token_expires_at=0,
                            updated_at=?
                        WHERE discord_id=?
                        """,
                        (status, revoke_reason if status == "revoked" else "", status, now, did),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE discord_users
                        SET guild_status=?, revoke_reason=?,
                            session_ver = CASE WHEN ? = 'revoked' THEN session_ver + 1 ELSE session_ver END,
                            updated_at=?
                        WHERE discord_id=?
                        """,
                        (status, revoke_reason if status == "revoked" else "", status, now, did),
                    )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM discord_users WHERE discord_id = ?", (did,)
                ).fetchone()
                return self._row_to_discord_user(updated, now=now) if updated else None
            finally:
                conn.close()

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

    def rotate_discord_key(self, discord_id: str) -> dict[str, Any] | None:
        """Replace a Discord user's API key value while keeping today's daily_usage intact."""
        did = str(discord_id).strip()
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                key_row = conn.execute(
                    "SELECT * FROM api_keys WHERE owner_type='discord' AND discord_id=? ORDER BY id ASC LIMIT 1",
                    (did,),
                ).fetchone()
                if key_row is None:
                    return None
                new_val = self._generate_key_value("sk-egg-")
                new_kid = compute_key_id(new_val)
                conn.execute(
                    "UPDATE api_keys SET key_value=?, key_id=?, updated_at=? WHERE id=?",
                    (new_val, new_kid, now, key_row["id"]),
                )
                self.peer.rotate(conn, key_row["key_id"], new_kid, now)
                updated = conn.execute(
                    "SELECT * FROM api_keys WHERE id = ?", (key_row["id"],)
                ).fetchone()
                conn.commit()
                return self._row_to_key(updated) if updated else None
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
        now = time.time()
        pt_today = pt_date_key(now)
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
        now = time.time()
        cycle_days = self.get_activation_cycle_days()
        lease_span = max(1, cycle_days if cycle_days > 0 else 7) * 86400.0
        with self._lock:
            conn = self._connect()
            try:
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
                        bump_session = True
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
                if patch.get("extend_activation"):
                    u["activated_at"] = now
                    u["activated_until"] = now + lease_span
                    u["guild_status"] = "active"
                    u["revoke_reason"] = ""
                if patch.get("revoke_lease"):
                    u["activated_until"] = 1.0
                    bump_session = True
                if patch.get("clear_ua_flags"):
                    u["ua_flag_count"] = 0
                    u["last_flagged_ua"] = ""
                if "penalty_stacks" in patch and patch["penalty_stacks"] is not None:
                    u["penalty_stacks"] = max(0, int(patch["penalty_stacks"]))
                    if u["penalty_stacks"] >= FREEZE_PENALTY_STACKS:
                        u["application_frozen"] = True
                        if not u.get("freeze_reason"):
                            u["freeze_reason"] = f"累计违规惩罚达 {u['penalty_stacks']} 层，申请资格已冻结"
                    elif "application_frozen" not in patch:
                        u["application_frozen"] = False
                        u["freeze_reason"] = ""
                if "application_frozen" in patch:
                    u["application_frozen"] = bool(patch["application_frozen"])
                    if not u["application_frozen"]:
                        u["freeze_reason"] = ""
                if "freeze_reason" in patch:
                    u["freeze_reason"] = str(patch["freeze_reason"] or "")
                if patch.get("clear_penalties"):
                    u["penalty_stacks"] = 0
                    u["application_frozen"] = False
                    u["freeze_reason"] = ""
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
                        _json_dumps(u["custom_bucket_limits"])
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
        total_limit: int = UNLIMITED,
        daily_total_override: int | None = None,
        bucket_limits_override: dict[str, int] | None = None,
        rpm_override: int | None = None,
        allowed_models: list[str] | None = None,
        allowed_account_tiers: list[str] | None = None,
        allow_web_search: bool = True,
        save_payload: bool = False,
    ) -> dict[str, Any]:
        now = time.time()
        kv = normalize_api_key(key_value) if key_value else self._generate_key_value(prefix)
        kid = compute_key_id(kv)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO api_keys
                    (key_value, key_id, owner_type, discord_id, name, enabled, allow_web_search,
                     expires_at, total_limit, total_used, daily_total_override, bucket_limits_override_json,
                     rpm_override, allowed_models_json, allowed_account_tiers_json, save_payload,
                     created_at, updated_at)
                    VALUES (?, ?, 'manual', NULL, ?, 1, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        kv,
                        kid,
                        (name or "friend").strip(),
                        1 if allow_web_search else 0,
                        float(expires_at) if expires_at is not None else None,
                        int(total_limit),
                        int(daily_total_override) if daily_total_override is not None else None,
                        _json_dumps(bucket_limits_override)
                        if bucket_limits_override is not None
                        else None,
                        int(rpm_override) if rpm_override is not None else None,
                        _json_dumps(allowed_models or []),
                        _json_dumps(allowed_account_tiers or []),
                        1 if save_payload else 0,
                        now,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM api_keys WHERE key_id = ?", (kid,)
                ).fetchone()
                conn.commit()
                assert row is not None
                return self._row_to_key(row)
            finally:
                conn.close()

    def list_keys(self) -> list[dict[str, Any]]:
        pt_today = pt_date_key()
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
        ts = time.time() if now is None else float(now)
        if not kd.get("enabled", True):
            return "disabled"
        if kd.get("expires_at") is not None and ts >= float(kd["expires_at"]):
            return "expired"
        tlim = int(kd.get("total_limit", UNLIMITED))
        if tlim != UNLIMITED and int(kd.get("total_used", 0)) >= tlim:
            return "exhausted"
        return "active"

    def get_key_by_id(self, row_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM api_keys WHERE id = ?", (row_id,)).fetchone()
                return self._row_to_key(r) if r else None
            finally:
                conn.close()

    def get_key_by_value(self, api_key: str) -> dict[str, Any] | None:
        full = normalize_api_key(api_key)
        if not full:
            return None
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute(
                    "SELECT * FROM api_keys WHERE key_value = ?", (full,)
                ).fetchone()
                return self._row_to_key(r) if r else None
            finally:
                conn.close()

    def update_key(self, row_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
        now = time.time()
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
                    k["enabled"] = bool(patch["enabled"])
                if "allow_web_search" in patch:
                    k["allow_web_search"] = bool(patch["allow_web_search"])
                if "save_payload" in patch:
                    k["save_payload"] = bool(patch["save_payload"])
                if "expires_at" in patch:
                    v = patch["expires_at"]
                    k["expires_at"] = float(v) if v not in (None, "") else None
                if "total_limit" in patch:
                    v = patch["total_limit"]
                    k["total_limit"] = int(v) if v not in (None, "") else UNLIMITED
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
                        _json_dumps(k["bucket_limits_override"])
                        if k["bucket_limits_override"] is not None
                        else None,
                        k["rpm_override"],
                        _json_dumps(k["allowed_models"]),
                        _json_dumps(k["allowed_account_tiers"]),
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
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM api_keys WHERE id = ?", (row_id,)).fetchone()
                if r is None:
                    return None
                prefix = "sk-egg-" if r["owner_type"] == "discord" else "sk-zy-"
                new_val = self._generate_key_value(prefix)
                new_kid = compute_key_id(new_val)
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
                    self.peer.tombstone(conn, "api_key", old[0], time.time())
                cur = conn.execute("DELETE FROM api_keys WHERE id = ?", (row_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def reset_daily_usage(self, subject_id: str, bucket_id: str | None = None, *, pt_date: str | None = None) -> int:
        day = pt_date or pt_date_key()
        with self._lock:
            conn = self._connect()
            try:
                if bucket_id:
                    cur = conn.execute(
                        "DELETE FROM daily_usage WHERE subject_id=? AND pt_date=? AND bucket_id=?",
                        (subject_id, day, bucket_id),
                    )
                else:
                    cur = conn.execute(
                        "DELETE FROM daily_usage WHERE subject_id=? AND pt_date=?",
                        (subject_id, day),
                    )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    # ------------------------------------------------------------------ Policy & Concurrency-Safe Quota Engine

    def _subject_id_for_key(self, key_row: dict[str, Any]) -> str:
        if key_row.get("owner_type") == "discord" and key_row.get("discord_id"):
            return f"discord:{key_row['discord_id']}"
        return "key:" + str(key_row["key_id"] if self.peer.enabled else key_row["id"])

    def resolve_effective_policy(self, key_row: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        """Resolve effective policy: Tier defaults -> Discord user overrides -> Key overrides."""
        ts = time.time() if now is None else float(now)
        buckets = self.list_buckets()
        default_bucket_map = {b["id"]: int(b["default_daily_limit"]) for b in buckets if b.get("enabled", True)}

        is_discord_key = key_row.get("owner_type") == "discord" and bool(key_row.get("discord_id"))
        discord_user: dict[str, Any] | None = None
        if key_row.get("discord_id"):
            discord_user = self.get_discord_user(str(key_row["discord_id"]))
        tier_id = (discord_user or {}).get("tier_id") or "default"
        tier = self.get_tier(tier_id)

        bucket_limits: dict[str, int] = dict(default_bucket_map)
        for bid, val in (tier.get("bucket_limits") or {}).items():
            bucket_limits[str(bid)] = int(val)
        daily_total_limit = int(tier.get("daily_total_limit", UNLIMITED))
        fallback_bucket_limit = int(tier.get("fallback_bucket_limit", 25))
        rpm_limit = int(tier.get("rpm_limit", 10))
        allowed_models = list(tier.get("allowed_models") or [])
        allowed_account_tiers = list(tier.get("allowed_account_tiers") or [])

        if discord_user is not None:
            if discord_user.get("custom_total_limit") is not None:
                daily_total_limit = int(discord_user["custom_total_limit"])
            if isinstance(discord_user.get("custom_bucket_limits"), dict):
                for bid, val in discord_user["custom_bucket_limits"].items():
                    bucket_limits[str(bid)] = int(val)
            if discord_user.get("custom_rpm_limit") is not None:
                rpm_limit = int(discord_user["custom_rpm_limit"])

        if key_row.get("daily_total_override") is not None:
            daily_total_limit = int(key_row["daily_total_override"])
        if isinstance(key_row.get("bucket_limits_override"), dict):
            for bid, val in key_row["bucket_limits_override"].items():
                bucket_limits[canonicalize_bucket_id(str(bid))] = int(val)
        if key_row.get("rpm_override") is not None:
            rpm_limit = int(key_row["rpm_override"])
        if key_row.get("allowed_models"):
            allowed_models = list(key_row["allowed_models"])
        if key_row.get("allowed_account_tiers"):
            allowed_account_tiers = list(key_row["allowed_account_tiers"])

        global_save = self.get_setting("global_save_payload", "0") == "1"
        save_payload = bool(global_save and key_row.get("save_payload", False))

        cycle_days = self.get_activation_cycle_days()
        # Manual keys are exempt from Discord guild revocation and periodic portal activation lease
        guild_status = str((discord_user or {}).get("guild_status") or "active") if is_discord_key else "active"
        revoke_reason = str((discord_user or {}).get("revoke_reason") or "") if is_discord_key else ""
        lease_required = bool(is_discord_key and cycle_days > 0)
        act_until = float((discord_user or {}).get("activated_until") or 0.0)
        lease_active = True if not lease_required else (act_until > ts)

        return {
            "subject_id": self._subject_id_for_key(key_row),
            "tier_id": tier_id,
            "tier_name": tier.get("name", tier_id),
            "is_banned": bool((discord_user or {}).get("is_banned", False)),
            "ban_reason": (discord_user or {}).get("ban_reason", ""),
            "guild_status": guild_status,
            "revoke_reason": revoke_reason,
            "lease_required": lease_required,
            "lease_active": lease_active,
            "activated_until": act_until,
            "cycle_days": cycle_days,
            "daily_total_limit": daily_total_limit,
            "bucket_limits": bucket_limits,
            "fallback_bucket_limit": fallback_bucket_limit,
            "rpm_limit": rpm_limit,
            "allowed_models": allowed_models,
            "allowed_account_tiers": allowed_account_tiers,
            "save_payload": save_payload,
            "buckets": buckets,
        }

    # ------------------------------------------------------------------ Model Security / User-Agent Engine

    def get_ua_security_policy(self) -> dict[str, Any]:
        mode = (self.get_setting("ua_filter_mode", "audit") or "audit").strip().lower()
        if mode not in VALID_UA_MODES:
            mode = "audit"
        deny_raw = self.get_setting("ua_denylist_patterns", serialize_ua_patterns(DEFAULT_UA_DENYLIST))
        allow_raw = self.get_setting("ua_allowlist_patterns", serialize_ua_patterns(DEFAULT_UA_ALLOWLIST))
        return {
            "mode": mode,
            "denylist_patterns": parse_ua_patterns(deny_raw),
            "allowlist_patterns": parse_ua_patterns(allow_raw),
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
            if m not in VALID_UA_MODES:
                raise ValueError(f"不支持的 UA 模式: {mode}")
            updates["ua_filter_mode"] = m
        if denylist_patterns is not None:
            updates["ua_denylist_patterns"] = serialize_ua_patterns(denylist_patterns)
        if allowlist_patterns is not None:
            updates["ua_allowlist_patterns"] = serialize_ua_patterns(allowlist_patterns)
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
        """Evaluate client User-Agent, record telemetry, and enforce policy for Discord community keys.

        Admin manual keys (`owner_type != 'discord'`) and local loopback ops probes (`127.0.0.1` / `::1`)
        are exempt from both UA blocking and community `observed_user_agents` risk-board pollution.
        """
        ts = time.time() if now is None else float(now)
        pol = self.get_ua_security_policy()
        norm_ua = normalize_ua(client_ua)
        is_discord_key = key_row.get("owner_type") == "discord" and bool(str(key_row.get("discord_id") or "").strip())
        if not is_discord_key or self._is_loopback_client_ip(client_ip):
            return UAVerdict(
                allowed=True,
                flagged=False,
                matched_rule="",
                normalized_ua=norm_ua,
                mode=pol["mode"],
            )

        verdict = evaluate_user_agent(
            client_ua,
            mode=pol["mode"],
            denylist=pol["denylist_patterns"],
            allowlist=pol["allowlist_patterns"],
        )
        did = str(key_row.get("discord_id") or "").strip()

        with self._lock:
            conn = self._connect()
            try:
                obs = conn.execute(
                    "SELECT sample_discord_ids_json FROM observed_user_agents WHERE user_agent = ?",
                    (norm_ua,),
                ).fetchone()
                samples: list[str] = _json_loads(obs["sample_discord_ids_json"], []) if obs else []
                if did and did not in samples:
                    samples = (samples + [did])[-50:]
                conn.execute(
                    """
                    INSERT INTO observed_user_agents
                    (user_agent, request_count, flagged_count, last_seen, sample_discord_ids_json)
                    VALUES (?, 1, ?, ?, ?)
                    ON CONFLICT(user_agent) DO UPDATE SET
                        request_count = request_count + 1,
                        flagged_count = flagged_count + ?,
                        last_seen = excluded.last_seen,
                        sample_discord_ids_json = excluded.sample_discord_ids_json
                    """,
                    (
                        norm_ua,
                        1 if verdict.flagged else 0,
                        ts,
                        _json_dumps(samples),
                        1 if verdict.flagged else 0,
                    ),
                )
                if did:
                    urow = conn.execute(
                        "SELECT recent_uas_json, ua_flag_count, last_flagged_ua FROM discord_users WHERE discord_id = ?",
                        (did,),
                    ).fetchone()
                    if urow is not None:
                        recent_uas: list[str] = _json_loads(urow["recent_uas_json"], [])
                        recent_uas = [norm_ua] + [x for x in recent_uas if x != norm_ua]
                        recent_uas = recent_uas[:5]
                        flag_cnt = int(urow["ua_flag_count"] or 0) + (1 if verdict.flagged else 0)
                        last_flag = norm_ua if verdict.flagged else str(urow["last_flagged_ua"] or "")
                        conn.execute(
                            """
                            UPDATE discord_users
                            SET recent_uas_json=?, ua_flag_count=?, last_flagged_ua=?
                            WHERE discord_id=?
                            """,
                            (_json_dumps(recent_uas), flag_cnt, last_flag, did),
                        )
                conn.commit()
            finally:
                conn.close()

        return verdict

    def delete_observed_ua(self, user_agent: str, *, now: float | None = None) -> bool:
        """Delete an observed UA entry and record a peer tombstone so standby nodes purge it too."""
        ua = (user_agent or "").strip()
        if not ua:
            return False
        ts = time.time() if now is None else float(now)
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
        reasons = Counter()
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
            v = evaluate_user_agent(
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
            samples = _json_loads(r["sample_discord_ids_json"], [])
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

    # ------------------------------------------------------------------ 4-Window Weighted Lottery, Rollover, Waste Audit & Appeals

    def is_lottery_mode_enabled(self) -> bool:
        return self.get_setting("lottery_mode_enabled", "1").strip() != "0"

    def is_maintenance_closed(self) -> bool:
        return self.get_setting("site_maintenance_closed", "0").strip() in ("1", "true", "True", "yes")

    def get_maintenance_message(self) -> str:
        msg = self.get_setting("site_maintenance_message", "").strip()
        return msg or "雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！"

    def get_lottery_config(self) -> dict[str, Any]:
        def _f(key: str, default: float, lo: float, hi: float) -> float:
            try:
                value = float(self.get_setting(key, str(default)) or default)
                return max(lo, min(hi, value)) if math.isfinite(value) else default
            except ValueError:
                return default

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(float(self.get_setting(key, str(default)) or default))))
            except (ValueError, OverflowError):
                return default

        return {
            "enabled": self.is_lottery_mode_enabled(),
            "window_times_bjt": self.get_setting("lottery_window_times_bjt", DEFAULT_WINDOW_TIMES_BJT) or DEFAULT_WINDOW_TIMES_BJT,
            "window_minutes": _i("lottery_window_minutes", DEFAULT_WINDOW_MINUTES, 1, 360),
            "pool_safety_ratio": _f("lottery_pool_safety_ratio", DEFAULT_POOL_SAFETY_RATIO, 0.1, 1.0),
            "weight_alpha": _f("lottery_weight_alpha", DEFAULT_WEIGHT_ALPHA, 0.2, 4.0),
            "pity_multiplier": _f("lottery_pity_multiplier", DEFAULT_PITY_MULTIPLIER, 1.0, 3.0),
            "penalty_factor": _f("lottery_penalty_factor", DEFAULT_PENALTY_FACTOR, 0.05, 1.0),
            "freeze_stacks": FREEZE_PENALTY_STACKS,
            "waste_threshold_pct": int(WASTE_THRESHOLD_RATIO * 100),
        }

    def sync_upstream_pool_totals(self, pool_totals: dict[str, Any] | None) -> dict[str, int]:
        """Auto-register newly discovered AI Studio chat models as 1:1 pg-* entries and cache live daily capacities."""
        if not pool_totals or not isinstance(pool_totals, dict):
            return self._load_cached_upstream_caps()
        existing_ids = {b["id"].lower() for b in self.list_buckets()}
        for m_name, pt in pool_totals.items():
            if not isinstance(pt, dict):
                continue
            up = normalize_base_model(str(m_name))
            if up not in APPROVED_GOOGLE_MODELS:
                continue
            pg_id = f"pg-{up}"
            if pg_id.lower() not in existing_ids:
                req_t = str(pt.get("required_tier") or "Free").strip().lower()
                is_paid = req_t in ("pro", "ultra", "ultra_20x")
                self.upsert_bucket(
                    pg_id,
                    display_name=pg_id,
                    match_patterns=[up, pg_id],
                    default_daily_limit=25 if is_paid else 50,
                    min_claim=10 if is_paid else 30,
                    max_claim=30 if is_paid else 50,
                    sort_order=95,
                )
                existing_ids.add(pg_id.lower())

        buckets = self.list_buckets()
        caps: dict[str, int] = {}
        for b in buckets:
            bid = b["id"]
            b_norm = normalize_base_model(bid)
            patterns = {normalize_base_model(str(p)) for p in (b.get("match_patterns") or []) if str(p).strip()}
            lim_val = 0
            for m_name, pt in pool_totals.items():
                if not isinstance(pt, dict):
                    continue
                up = normalize_base_model(str(m_name))
                if up == b_norm or up in patterns or str(m_name).lower() == bid.lower():
                    lim_val = max(lim_val, int(pt.get("limit") or 0))
            caps[bid] = lim_val
        self.set_settings({"upstream_bucket_caps_json": _json_dumps(caps)})
        return caps

    def _load_cached_upstream_caps(self) -> dict[str, int]:
        raw = self.get_setting("upstream_bucket_caps_json", "").strip()
        if not raw:
            return {}
        parsed = _json_loads(raw, {})
        if not isinstance(parsed, dict):
            return {}
        out: dict[str, int] = {}
        for k, v in parsed.items():
            if not isinstance(v, (int, float)):
                continue
            cid = canonicalize_bucket_id(str(k))
            if cid:
                out[cid] = max(out.get(cid, 0), int(v))
        return out

    def has_complete_upstream_caps(self) -> bool:
        caps = self._load_cached_upstream_caps()
        if not caps:
            return False
        enabled_ids = [b["id"] for b in self.list_buckets() if b.get("enabled", True)]
        return all(bid in caps for bid in enabled_ids)

    def _compute_manual_key_deductions_locked(
        self, conn: sqlite3.Connection, *, pt_day: str, buckets: list[dict[str, Any]], ts: float
    ) -> dict[str, int]:
        usage = {(r["subject_id"], r["bucket_id"]): int(r["success_count"]) for r in conn.execute("""
            SELECT subject_id, bucket_id, success_count FROM daily_usage
            WHERE pt_date=? AND subject_id LIKE 'key:%'
        """, (pt_day,))}
        deductions = {b["id"]: 0 for b in buckets}
        for key in conn.execute("""
            SELECT id, key_id, enabled, expires_at, total_limit, total_used,
                   allowed_models_json, bucket_limits_override_json
            FROM api_keys WHERE owner_type='manual' OR discord_id IS NULL
        """):
            total, spent = int(key["total_limit"]), int(key["total_used"])
            active = (bool(key["enabled"]) and (key["expires_at"] is None or ts < float(key["expires_at"]))
                      and (total == UNLIMITED or spent < total))
            allowed = (_json_loads(key["allowed_models_json"], []) or []) if active else []
            allowed_ids = {canonicalize_bucket_id(str(m)) for m in allowed}
            overrides = (_json_loads(key["bucket_limits_override_json"], {}) or {}) if active else {}
            limits = {canonicalize_bucket_id(str(k)): int(v) for k, v in overrides.items()}
            for b in buckets:
                bid = b["id"]
                # Standalone stores use the numeric row ID, peers use the stable key ID.
                used = usage.get((f"key:{key['key_id']}", bid), 0)
                if not self.peer.enabled:
                    used += usage.get((f"key:{key['id']}", bid), 0)
                reserve = limits.get(bid, 0)
                if reserve > 0 and allowed and bid not in allowed_ids:
                    if not any(resolve_bucket(m, [b]) == bid or fnmatchcase(bid, m)
                               or any(fnmatchcase(pattern, m) for pattern in b.get("match_patterns", []))
                               for m in allowed):
                        reserve = 0
                if total != UNLIMITED:
                    reserve = min(reserve, max(0, total - spent) + used)
                deductions[bid] += max(used, reserve)
        return deductions

    def resolve_bucket_daily_pool(
        self, bucket: dict[str, Any], *, caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None, manual_deductions: dict[str, int] | None = None,
    ) -> int:
        if manual_deductions is None:
            ts = time.time()
            with closing(self._connect()) as conn:
                manual_deductions = self._compute_manual_key_deductions_locked(
                    conn, pt_day=pt_date_key(ts), buckets=[bucket], ts=ts)
        raw = self._raw_bucket_daily_pool(bucket, caps_map=caps_map, safety_ratio=safety_ratio)
        return max(0, raw - manual_deductions.get(bucket["id"], 0))

    def _raw_bucket_daily_pool(
        self,
        bucket: dict[str, Any],
        *,
        caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None,
    ) -> int:
        ov = int(bucket.get("daily_pool_override", -1))
        if ov >= 0:
            return ov
        caps = self._load_cached_upstream_caps() if caps_map is None else caps_map
        ratio = (
            self.get_lottery_config()["pool_safety_ratio"]
            if safety_ratio is None
            else max(0.1, min(1.0, float(safety_ratio)))
        )
        bid = str(bucket["id"])
        if caps and bid in caps:
            raw_cap = int(caps.get(bid, 0))
            return max(0, int(raw_cap * ratio))
        if caps:
            return 0
        return int(DEFAULT_FALLBACK_DAILY_POOLS.get(bid, 160))

    def _apply_penalty_delta_locked(
        self,
        conn: sqlite3.Connection,
        *,
        discord_id: str,
        pt_date: str,
        reason_code: str,
        delta_stacks: int,
        snapshot: str,
        ts: float,
    ) -> int:
        urow = conn.execute(
            "SELECT penalty_stacks, application_frozen, freeze_reason FROM discord_users WHERE discord_id = ?",
            (discord_id,),
        ).fetchone()
        if urow is None:
            return 0
        cur_stacks = int(urow["penalty_stacks"] or 0)
        new_stacks = max(0, cur_stacks + int(delta_stacks))
        frozen = 1 if (new_stacks >= FREEZE_PENALTY_STACKS or (int(urow["application_frozen"] or 0) and delta_stacks >= 0 and new_stacks >= FREEZE_PENALTY_STACKS)) else 0
        freeze_reason = str(urow["freeze_reason"] or "")
        if new_stacks >= FREEZE_PENALTY_STACKS:
            frozen = 1
            freeze_reason = f"累计违规惩罚达 {new_stacks} 层（{snapshot[:80]}），申请窗口已关闭，请通过门户申诉。"
        elif delta_stacks < 0 and new_stacks < FREEZE_PENALTY_STACKS:
            frozen = 0
            freeze_reason = ""
        conn.execute(
            """
            UPDATE discord_users
            SET penalty_stacks=?, application_frozen=?, freeze_reason=?, updated_at=?
            WHERE discord_id=?
            """,
            (new_stacks, frozen, freeze_reason, ts, discord_id),
        )
        conn.execute(
            """
            INSERT INTO penalty_events (uid, discord_id, pt_date, reason_code, delta_stacks, stacks_after, snapshot, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uuid.uuid4().hex, discord_id, pt_date, reason_code, int(delta_stacks), new_stacks, snapshot[:500], ts),
        )
        return new_stacks

    def _ensure_day_windows_locked(
        self,
        conn: sqlite3.Connection,
        pt_day: str,
        cfg: dict[str, Any],
        ts: float,
    ) -> list[sqlite3.Row]:
        _, _, _, scheduled_slots = build_daily_schedule(
            pt_date_str=pt_day,
            window_times_raw=cfg["window_times_bjt"],
            window_minutes=cfg["window_minutes"],
        )
        existing_rows = {
            int(r["window_idx"]): r
            for r in conn.execute(
                "SELECT * FROM lottery_windows WHERE pt_date = ? ORDER BY window_idx ASC",
                (pt_day,),
            ).fetchall()
        }
        scheduled_indices = {s.window_idx for s in scheduled_slots}
        for slot in scheduled_slots:
            ex = existing_rows.get(slot.window_idx)
            if ex is None:
                seed = secrets.token_hex(32)
                shash = hashlib.sha256(seed.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT INTO lottery_windows
                    (pt_date, window_idx, label_bjt, start_ts, end_ts, is_bonus, status, server_seed, seed_hash, summary_json, settled_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 0, 'pending', ?, ?, '{}', 0, ?)
                    """,
                    (pt_day, slot.window_idx, slot.label_bjt, slot.start_ts, slot.end_ts, seed, shash, ts),
                )
            elif ex["is_bonus"] or ex["manual_override"]:
                continue
            elif ex["status"] == "settled" and ex["end_ts"] <= ts:
                # A schedule edit can move an empty automatic draw back into the future.
                if (ex["label_bjt"], ex["start_ts"], ex["end_ts"]) == (slot.label_bjt, slot.start_ts, slot.end_ts):
                    continue
                conn.execute(
                    """
                    UPDATE lottery_windows AS w SET label_bjt=?, start_ts=?, end_ts=?,
                        status=CASE WHEN ? THEN 'pending' ELSE status END,
                        settled_at=CASE WHEN ? THEN 0 ELSE settled_at END,
                        summary_json=CASE WHEN ? THEN '{}' ELSE summary_json END
                    WHERE pt_date=? AND window_idx=? AND status='settled' AND manual_override=0
                      AND NOT EXISTS (SELECT 1 FROM lottery_applications a
                                      WHERE a.pt_date=w.pt_date AND a.window_idx=w.window_idx)
                      AND NOT EXISTS (SELECT 1 FROM quota_grants g
                                      WHERE g.pt_date=w.pt_date AND g.window_idx=w.window_idx)
                    """,
                    (slot.label_bjt, slot.start_ts, slot.end_ts, *([slot.end_ts > ts] * 3), pt_day, slot.window_idx),
                )
            elif ex["status"] == "pending":
                conn.execute(
                    """
                    UPDATE lottery_windows
                    SET label_bjt=?, start_ts=?, end_ts=?
                    WHERE pt_date=? AND window_idx=? AND status='pending' AND manual_override=0
                    """,
                    (slot.label_bjt, slot.start_ts, slot.end_ts, pt_day, slot.window_idx),
                )
        # Remove obsolete unsettled non-bonus slots if admin reduced window count
        for w_idx, ex in existing_rows.items():
            if w_idx not in scheduled_indices and not int(ex["is_bonus"] or 0) and ex["status"] == "pending":
                conn.execute(
                    "DELETE FROM lottery_windows WHERE pt_date=? AND window_idx=? AND status='pending' AND manual_override=0",
                    (pt_day, w_idx),
                )
        return conn.execute(
            "SELECT * FROM lottery_windows WHERE pt_date = ? ORDER BY start_ts ASC, window_idx ASC",
            (pt_day,),
        ).fetchall()

    def _audit_past_grants_locked(self, conn: sqlite3.Connection, pt_today: str, ts: float) -> int:
        conn.execute("""
            UPDATE quota_grants SET status='expired', updated_at=?
            WHERE pt_date < ? AND status='active' AND audit_status != 'pending'
        """, (ts, pt_today))
        pending_grants = conn.execute(
            "SELECT * FROM quota_grants WHERE pt_date < ? AND audit_status = 'pending' ORDER BY id ASC",
            (pt_today,),
        ).fetchall()
        if not pending_grants:
            return 0
        maint_row = conn.execute(
            "SELECT value FROM system_settings WHERE key='site_maintenance_closed' LIMIT 1"
        ).fetchone()
        if maint_row and str(maint_row["value"] or "").strip() in ("1", "true", "True", "yes"):
            conn.execute(
                "UPDATE quota_grants SET status=CASE WHEN status='active' THEN 'expired' ELSE status END, audit_status='exempt_outage', updated_at=? WHERE pt_date < ? AND audit_status='pending'",
                (ts, pt_today),
            )
            return len(pending_grants)
        buckets_by_id = {
            str(r["id"]): int(r["min_claim"] or 10)
            for r in conn.execute("SELECT id, min_claim FROM model_buckets").fetchall()
        }
        outage_cache: dict[tuple[str, str], bool] = {}
        audited_count = 0

        for g in pending_grants:
            gid = int(g["id"])
            g_day = str(g["pt_date"])
            bid = str(g["bucket_id"])
            did = str(g["discord_id"])
            w_idx = int(g["window_idx"])
            g_status = str(g["status"])

            if g_status == "revoked_junk":
                conn.execute(
                    "UPDATE quota_grants SET audit_status='already_penalized_junk', updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            # Check upstream outage exemption on (g_day, bid)
            okey = (g_day, bid)
            if okey not in outage_cache:
                lrow = conn.execute(
                    """
                    SELECT COUNT(*) AS tot,
                           SUM(CASE WHEN status_code >= 429 AND error_type NOT IN ('rpm_limit_exceeded', 'bucket_quota_exceeded', 'grant_quota_exhausted') THEN 1 ELSE 0 END) AS up_err
                    FROM request_logs WHERE pt_date = ? AND bucket_id = ?
                    """,
                    (g_day, bid),
                ).fetchone()
                tot_calls = int(lrow["tot"] or 0) if lrow else 0
                up_errs = int(lrow["up_err"] or 0) if lrow else 0
                outage_cache[okey] = tot_calls >= 5 and (up_errs / max(1, tot_calls)) > 0.40

            if outage_cache[okey]:
                conn.execute(
                    "UPDATE quota_grants SET status=CASE WHEN status='active' THEN 'expired' ELSE status END, audit_status='exempt_outage', updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            non_returned_q = max(0, int(g["granted_quota"]) - int(g["returned_eligible"] or 0))
            if non_returned_q <= 0:
                conn.execute(
                    "UPDATE quota_grants SET status=CASE WHEN status='active' THEN 'returned' ELSE status END, audit_status='exempt_returned', waste_ratio=0.0, updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            easter_egg_q = max(0, int(g["easter_egg_quota"] or 0))
            q_eff = max(0, non_returned_q - easter_egg_q)
            if q_eff <= 0:
                conn.execute(
                    "UPDATE quota_grants SET status=CASE WHEN status='active' THEN 'expired' ELSE status END, audit_status='exempt_easter_egg', waste_ratio=0.0, updated_at=? WHERE id=?",
                    (ts, gid),
                )
                audited_count += 1
                continue

            used_v = min(q_eff, max(0, int(g["used_valid"] or 0)))
            waste_r = round((q_eff - used_v) / float(q_eff), 4)
            conn.execute(
                """
                UPDATE quota_grants
                SET status=CASE WHEN status='active' THEN 'expired' ELSE status END,
                    audit_status='audited', waste_ratio=?, updated_at=?
                WHERE id=?
                """,
                (waste_r, ts, gid),
            )
            audited_count += 1

            if used_v == 0:
                self._apply_penalty_delta_locked(
                    conn,
                    discord_id=did,
                    pt_date=g_day,
                    reason_code="zero_usage",
                    delta_stacks=2,
                    snapshot=f"{g_day} 第 {w_idx} 锅中签 {bid} 共 {q_eff} 次，直到刷新 0 次使用（浪费度 100%）",
                    ts=ts,
                )
            elif (q_eff - used_v) * 100 > q_eff * round(WASTE_THRESHOLD_RATIO * 100):
                pct = int(round(waste_r * 100))
                self._apply_penalty_delta_locked(
                    conn,
                    discord_id=did,
                    pt_date=g_day,
                    reason_code="high_waste",
                    delta_stacks=1,
                    snapshot=f"{g_day} 第 {w_idx} 锅中签 {bid} 有效持有 {q_eff} 次，仅使用 {used_v} 次（浪费度 {pct}% > 40%）",
                    ts=ts,
                )
            else:
                min_c = buckets_by_id.get(bid, 10)
                if q_eff >= max(1, min_c // 2):
                    urow = conn.execute(
                        "SELECT penalty_stacks, application_frozen FROM discord_users WHERE discord_id = ?",
                        (did,),
                    ).fetchone()
                    if urow and 0 < int(urow["penalty_stacks"] or 0) < FREEZE_PENALTY_STACKS and not int(urow["application_frozen"] or 0):
                        self._apply_penalty_delta_locked(
                            conn,
                            discord_id=did,
                            pt_date=g_day,
                            reason_code="good_fulfillment",
                            delta_stacks=-1,
                            snapshot=f"{g_day} 第 {w_idx} 锅中签 {bid} 良性履约（使用 {used_v}/{q_eff} 次，浪费度 <= 40%），自动消除 1 层 DEBUFF",
                            ts=ts,
                        )
        return audited_count

    def _compute_window_bucket_pools_locked(
        self,
        conn: sqlite3.Connection,
        *,
        pt_day: str,
        window_idx: int,
        is_bonus: bool,
        num_regular_windows: int,
        buckets: list[dict[str, Any]],
        caps_map: dict[str, int],
        safety_ratio: float,
        ts: float | None = None,
    ) -> dict[str, dict[str, int]]:
        rows = conn.execute("""
            SELECT window_idx, is_bonus, start_ts, end_ts, status FROM lottery_windows
            WHERE pt_date=? ORDER BY window_idx ASC
        """, (pt_day,)).fetchall()
        reg_rows = [w for w in rows if not int(w["is_bonus"] or 0)]
        bon_rows = sorted(
            (w for w in rows if int(w["is_bonus"] or 0)),
            key=lambda w: (float(w["start_ts"]), int(w["window_idx"])),
        )
        ordered: list[Any] = []
        b_cur = 0
        for rw in reg_rows:
            while b_cur < len(bon_rows) and float(bon_rows[b_cur]["start_ts"]) <= float(rw["start_ts"]):
                ordered.append(bon_rows[b_cur])
                b_cur += 1
            ordered.append(rw)
        ordered.extend(bon_rows[b_cur:])
        target = next((i for i, w in enumerate(ordered) if w["window_idx"] == window_idx), len(ordered))
        if target == len(ordered):
            ordered.append({"window_idx": window_idx, "is_bonus": is_bonus})
        regular = [i for i, w in enumerate(ordered) if not w["is_bonus"]]
        num_reg = max(1, len(regular))
        last_reg = regular[-1] if regular else len(ordered) - 1
        # A bonus after the penultimate regular pot inherits the final sweep.
        penultimate = regular[-2] if len(regular) >= 2 else -1
        net = {(r["window_idx"], r["bucket_id"]): max(0, int(r["net_alloc"]))
               for r in conn.execute("""
                   SELECT window_idx, bucket_id, COALESCE(SUM(granted_quota - returned_eligible), 0) AS net_alloc
                   FROM quota_grants WHERE pt_date=? GROUP BY window_idx, bucket_id
               """, (pt_day,))}
        deductions = self._compute_manual_key_deductions_locked(
            conn, pt_day=pt_day, buckets=buckets, ts=time.time() if ts is None else ts)
        out = {}
        for b in buckets:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            raw = self._raw_bucket_daily_pool(b, caps_map=caps_map, safety_ratio=safety_ratio)
            total = max(0, raw - deductions[bid])
            floor_q = int(b.get("max_claim", 30)) if int(b.get("daily_pool_override", -1)) < 0 else 0
            step = min(total, floor_q) if 0 < total < floor_q * num_reg else total // num_reg
            allocations = [net.get((w["window_idx"], bid), 0) for w in ordered]
            unlocked = prior = 0
            for pos, w in enumerate(ordered[:target + 1]):
                unlocked = max(unlocked, prior)
                budget = max(0, total - unlocked)
                sweep = pos >= last_reg or (w["is_bonus"] and regular and pos > penultimate)
                share = budget if sweep else min(step, budget)
                unlocked += share
                if pos < target:
                    prior += allocations[pos]
            available = max(0, unlocked - prior)
            out[bid] = {
                "raw_daily": raw,
                "manual_reserved": deductions[bid],
                "daily_total": total,
                "daily_remaining": max(0, total - sum(allocations)),
                "base_share": share,
                "unlocked_cum": unlocked,
                "net_used_prior": prior,
                "available": available,
                "rollover": max(0, available - share),
            }
        return out

    def _settle_single_window_locked(
        self,
        conn: sqlite3.Connection,
        w_row: sqlite3.Row,
        *,
        pt_today: str,
        cfg: dict[str, Any],
        buckets: list[dict[str, Any]],
        caps_map: dict[str, int],
        ts: float,
    ) -> dict[str, Any]:
        w_day = str(w_row["pt_date"])
        w_idx = int(w_row["window_idx"])
        is_bonus = bool(w_row["is_bonus"])
        seed = str(w_row["server_seed"])

        # If window belongs to a past PT day, close cleanly without granting expired quota
        if w_day < pt_today:
            conn.execute(
                "UPDATE lottery_applications SET status='lost', note='跨日自动过期', updated_at=? WHERE pt_date=? AND window_idx=? AND status='pending'",
                (ts, w_day, w_idx),
            )
            conn.execute(
                "UPDATE lottery_windows SET status='settled', settled_at=?, summary_json='{}' WHERE pt_date=? AND window_idx=?",
                (ts, w_day, w_idx),
            )
            return {}

        reg_cnt_row = conn.execute(
            "SELECT COUNT(*) FROM lottery_windows WHERE pt_date=? AND is_bonus=0",
            (w_day,),
        ).fetchone()
        num_reg = max(1, int(reg_cnt_row[0] or 4))
        pools = self._compute_window_bucket_pools_locked(
            conn,
            pt_day=w_day,
            window_idx=w_idx,
            is_bonus=is_bonus,
            num_regular_windows=num_reg,
            buckets=buckets,
            caps_map=caps_map,
            safety_ratio=cfg["pool_safety_ratio"], ts=ts,
        )
        buckets_by_id = {b["id"]: b for b in buckets}

        pending_apps = conn.execute(
            "SELECT * FROM lottery_applications WHERE pt_date=? AND window_idx=? AND status='pending' ORDER BY id ASC",
            (w_day, w_idx),
        ).fetchall()

        is_final_regular = not is_bonus and not conn.execute("""
            SELECT 1 FROM lottery_windows WHERE pt_date=? AND is_bonus=0
            AND window_idx > ? LIMIT 1
        """, (w_day, w_idx)).fetchone()
        active_grant_map: dict[str, tuple[int, str]] = {
            str(r["discord_id"]): (int(r["id"]), r["bucket_id"])
            for r in conn.execute(
                "SELECT id, discord_id, bucket_id FROM quota_grants WHERE pt_date=? AND status='active' AND (granted_quota - returned_quota - used_valid) > 0",
                (w_day,),
            ).fetchall()
        }

        by_bucket_apps: dict[str, list[dict[str, Any]]] = {}
        for app in pending_apps:
            did = str(app["discord_id"])
            bid = str(app["bucket_id"])
            app_id = int(app["id"])
            urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
            b_spec = buckets_by_id.get(bid)
            if (
                urow is None
                or b_spec is None or bid not in pools
                or bool(urow["is_banned"])
                or str(urow["guild_status"] or "active") != "active"
                or bool(urow["application_frozen"])
                or int(urow["penalty_stacks"] or 0) >= FREEZE_PENALTY_STACKS
                or did in active_grant_map
            ):
                conn.execute(
                    "UPDATE lottery_applications SET status='disqualified', note='结算时账号不符合申领条件或已持有有效额度', updated_at=? WHERE id=?",
                    (ts, app_id),
                )
                continue
            loss_k = int(urow["daily_loss_streak"] or 0) if str(urow["loss_streak_date"] or "") == w_day else 0
            p_stacks = int(urow["penalty_stacks"] or 0)
            q_req = int(app["requested_quota"])
            w_val = compute_applicant_weight(
                requested_quota=q_req,
                min_claim=int(b_spec["min_claim"]),
                alpha=cfg["weight_alpha"],
                loss_streak=loss_k,
                pity_multiplier=cfg["pity_multiplier"],
                penalty_stacks=p_stacks,
                penalty_factor=cfg["penalty_factor"],
            )
            by_bucket_apps.setdefault(bid, []).append(
                {
                    "app_id": app_id,
                    "discord_id": did,
                    "requested_quota": q_req,
                    "weight": w_val,
                    "loss_streak_before": loss_k,
                }
            )

        summary: dict[str, Any] = {}
        all_valid_cands = {}
        rem_by_bucket = {}
        for bid, pinfo in pools.items():
            cands = by_bucket_apps.get(bid, [])
            drawn, rem_pool = run_weighted_bucket_draw(
                server_seed=seed,
                pt_date=w_day,
                window_idx=w_idx,
                bucket_id=bid,
                pool_available=pinfo["available"],
                applicants=cands,
            )
            winners_cnt = 0
            granted_sum = 0
            for item in drawn:
                did = item["discord_id"]
                all_valid_cands[did] = {**item, "bucket_id": bid}
                if item["won"]:
                    winners_cnt += 1
                    g_q = int(item["granted_quota"])
                    granted_sum += g_q
                    conn.execute(
                        """
                        UPDATE lottery_applications
                        SET status='won', granted_quota=?, final_weight=?, draw_score=?, updated_at=?
                        WHERE id=?
                        """,
                        (g_q, item["weight"], round(float(item["score"]), 6), ts, item["app_id"]),
                    )
                    grant = conn.execute(
                        """
                        INSERT INTO quota_grants
                        (pt_date, window_idx, discord_id, bucket_id, granted_quota, used_valid,
                         returned_quota, returned_eligible, junk_strikes, status, audit_status, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 'active', 'pending', ?, ?)
                        """,
                        (w_day, w_idx, did, bid, g_q, ts, ts),
                    )
                    active_grant_map[did] = (grant.lastrowid, bid)
                    conn.execute(
                        "UPDATE discord_users SET loss_streak_date=?, daily_loss_streak=0, updated_at=? WHERE discord_id=?",
                        (w_day, ts, did),
                    )
                else:
                    new_streak = int(item["loss_streak_before"]) + 1
                    conn.execute(
                        """
                        UPDATE lottery_applications
                        SET status='lost', granted_quota=0, final_weight=?, draw_score=?, updated_at=?
                        WHERE id=?
                        """,
                        (item["weight"], round(float(item["score"]), 6), ts, item["app_id"]),
                    )
                    conn.execute(
                        "UPDATE discord_users SET loss_streak_date=?, daily_loss_streak=?, updated_at=? WHERE discord_id=?",
                        (w_day, new_streak, ts, did),
                    )
            rem_by_bucket[bid] = rem_pool
            summary[bid] = {
                "pool_available": pinfo["available"],
                "applicants": len(cands),
                "winners": winners_cnt,
                "granted_sum": granted_sum,
                "rolled_over": rem_pool,
            }

        # Finish every normal draw first, then run global Priority 1 (same-bucket losers)
        # -> Priority 2 (cross-bucket losers) -> Priority 3 (same-bucket winners add-on).
        if is_final_regular and all_valid_cands:
            awards_by_bucket: dict[str, list[dict[str, Any]]] = {b_id: [] for b_id in rem_by_bucket}
            for kind in ("easter_egg", "easter_egg_cross", "easter_egg_addon"):
                for bid in list(rem_by_bucket):
                    rem_left = rem_by_bucket[bid]
                    if rem_left <= 0:
                        continue
                    cap_gift = max(1, int(buckets_by_id[bid].get("max_claim", 30)))
                    rng = random.Random(hmac.new(
                        seed.encode("utf-8"), f"easter_egg:{kind}:{w_day}:{w_idx}:{bid}".encode("utf-8"),
                        hashlib.sha256,
                    ).digest())
                    candidates: list[str] = []
                    for did, cand in sorted(all_valid_cands.items()):
                        if kind == "easter_egg":
                            if not cand["won"] and cand["bucket_id"] == bid and did not in active_grant_map:
                                candidates.append(did)
                        elif kind == "easter_egg_cross":
                            if not cand["won"] and cand["bucket_id"] != bid and did not in active_grant_map:
                                candidates.append(did)
                        else:
                            if cand["won"] and cand["bucket_id"] == bid and active_grant_map.get(did, (0, ""))[1] == bid:
                                candidates.append(did)
                    if not candidates:
                        continue
                    rng.shuffle(candidates)
                    for did in candidates:
                        if not rem_left:
                            break
                        gift = min(rem_left, cap_gift)
                        rem_left -= gift
                        app_id = all_valid_cands[did]["app_id"]
                        if kind == "easter_egg_addon":
                            gid = active_grant_map[did][0]
                            conn.execute("""
                                UPDATE quota_grants SET granted_quota=granted_quota+?,
                                    easter_egg_quota=easter_egg_quota+?, updated_at=? WHERE id=?
                            """, (gift, gift, ts, gid))
                            note = f"彩蛋加餐：额外幸运获赠 +{gift} 次（加餐免浪费核算）"
                            conn.execute("""
                                UPDATE lottery_applications SET granted_quota=granted_quota+?,
                                    note=?, updated_at=? WHERE id=?
                            """, (gift, note, ts, app_id))
                        else:
                            grant = conn.execute("""
                                INSERT INTO quota_grants (pt_date, window_idx, discord_id, bucket_id,
                                    granted_quota, easter_egg_quota, status, audit_status, created_at, updated_at)
                                VALUES (?, ?, ?, ?, ?, ?, 'active', 'exempt_easter_egg', ?, ?)
                            """, (w_day, w_idx, did, bid, gift, gift, ts, ts))
                            active_grant_map[did] = (grant.lastrowid, bid)
                            source = "尾盘" if kind == "easter_egg" else "跨池"
                            note = f"彩蛋锦鲤：{source}幸运获赠 {gift} 次（免浪费核算）"
                            conn.execute("""
                                UPDATE lottery_applications SET bucket_id=?, status='won', granted_quota=?,
                                    note=?, updated_at=? WHERE id=?
                            """, (bid, gift, note, ts, app_id))
                            conn.execute("""
                                UPDATE discord_users SET daily_loss_streak=0, loss_streak_date=?,
                                    updated_at=? WHERE discord_id=?
                            """, (w_day, ts, did))
                            summary[bid]["winners"] += 1
                        awards_by_bucket[bid].append({"discord_id": did, "quota": gift, "kind": kind})
                    rem_by_bucket[bid] = rem_left
            for bid, awards in awards_by_bucket.items():
                gifted = sum(a["quota"] for a in awards)
                summary[bid].update(rolled_over=rem_by_bucket[bid], easter_egg_granted_sum=gifted,
                                    easter_egg_awards=awards)
                summary[bid]["granted_sum"] += gifted

        conn.execute(
            "UPDATE lottery_windows SET status='settled', settled_at=?, summary_json=? WHERE pt_date=? AND window_idx=?",
            (ts, _json_dumps(summary), w_day, w_idx),
        )
        return summary

    def tick_lottery_and_audits(self, *, now: float | None = None, peer_ready: bool = False) -> dict[str, Any]:
        """Idempotently audit yesterday's expired grants and settle any closed lottery windows."""
        ts = time.time() if now is None else float(now)
        pt_today = pt_date_key(ts)
        cfg = self.get_lottery_config()
        buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
        caps_map = self._load_cached_upstream_caps()
        settled_windows: list[tuple[str, int]] = []
        audited = 0

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if self._last_audited_pt_date != pt_today:
                    conn.execute("DELETE FROM lottery_arena_events WHERE created_at<?", (ts-7*86400,))
                    audited = self._audit_past_grants_locked(conn, pt_today, ts)
                self._ensure_day_windows_locked(conn, pt_today, cfg, ts)
                due_rows = conn.execute(
                    "SELECT * FROM lottery_windows WHERE status='pending' AND end_ts <= ? ORDER BY pt_date ASC, start_ts ASC, window_idx ASC",
                    (ts,),
                ).fetchall()
                draw_primary = self.peer.is_draw_primary() if due_rows and self.peer.enabled else True
                for w_row in due_rows:
                    # 1 changes the schedule only. 2 is an explicit immediate draw.
                    if self.peer.enabled and w_row["manual_override"] != 2:
                        if not draw_primary and ts < w_row["end_ts"] + 60:
                            continue
                        if draw_primary and self.peer._task and not peer_ready:
                            # The async ticker pulls final applications before executing the draw.
                            continue
                    self._settle_single_window_locked(
                        conn,
                        w_row,
                        pt_today=pt_today,
                        cfg=cfg,
                        buckets=buckets,
                        caps_map=caps_map,
                        ts=ts,
                    )
                    settled_windows.append((str(w_row["pt_date"]), int(w_row["window_idx"])))
                conn.commit()
                self._last_audited_pt_date = pt_today
            finally:
                conn.close()
        return {"pt_date": pt_today, "audited_grants": audited, "settled_windows": settled_windows}

    def admin_open_bonus_window(self, *, duration_minutes: int = 30, label: str = "加开锅", now: float | None = None) -> dict[str, Any]:
        """Immediately open a temporary bonus lottery window using any remaining unallocated daily pool."""
        ts = time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = pt_date_key(ts)
        dur = max(1, min(int(duration_minutes), 240)) * 60.0
        end_ts = min(ts + dur, next_pt_midnight_ts(ts))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                open_row = conn.execute(
                    "SELECT window_idx FROM lottery_windows WHERE pt_date=? AND status='pending' AND start_ts <= ? AND end_ts > ?",
                    (pt_today, ts, ts),
                ).fetchone()
                if open_row is not None:
                    raise ValueError(f"当前第 {open_row['window_idx']} 锅正在开放中，无需重复加开。")
                max_idx_row = conn.execute(
                    "SELECT COALESCE(MAX(window_idx), 0) FROM lottery_windows WHERE pt_date=?",
                    (pt_today,),
                ).fetchone()
                next_idx = int(max_idx_row[0] or 0) + 1
                seed = secrets.token_hex(32)
                shash = hashlib.sha256(seed.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT INTO lottery_windows
                    (pt_date, window_idx, label_bjt, start_ts, end_ts, is_bonus, status, server_seed, seed_hash, summary_json, settled_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, 'pending', ?, ?, '{}', 0, ?)
                    """,
                    (pt_today, next_idx, label[:24] or "加开锅", ts, end_ts, seed, shash, ts),
                )
                conn.commit()
                return {"ok": True, "pt_date": pt_today, "window_idx": next_idx, "start_ts": ts, "end_ts": end_ts}
            finally:
                conn.close()

    def admin_window_action(
        self, window_idx: int, action: str, duration_minutes: int = 30, now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        day = pt_date_key(ts)
        if action not in ("open_now", "settle_now") or not 1 <= window_idx < 2**63:
            raise ValueError("无效的窗口或操作")
        cfg = self.get_lottery_config()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                self._ensure_day_windows_locked(conn, day, cfg, ts)
                if action == "open_now":
                    end = ts + max(5, min(180, int(duration_minutes))) * 60
                    cur = conn.execute(
                        """UPDATE lottery_windows SET start_ts=?, end_ts=?, manual_override=1
                           WHERE pt_date=? AND window_idx=? AND status='pending' AND start_ts>?""",
                        (ts, end, day, window_idx, ts),
                    )
                else:
                    cur = conn.execute(
                        """UPDATE lottery_windows SET end_ts=MIN(end_ts, ?), manual_override=2
                           WHERE pt_date=? AND window_idx=? AND status='pending'""",
                        (ts, day, window_idx),
                    )
                if cur.rowcount != 1:
                    raise ValueError("窗口不存在或当前状态不允许此操作")
                conn.commit()
            finally:
                conn.close()
            # Activity runs the normal due-window settlement at this same timestamp.
            return {"ok": True, "activity": self.get_admin_lottery_activity(now=ts)}

    def admin_force_settle_open_window(self, *, now: float | None = None) -> dict[str, Any]:
        """Close the currently open window immediately and execute the weighted lottery draw right now."""
        ts = time.time() if now is None else float(now)
        pt_today = pt_date_key(ts)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE lottery_windows SET end_ts = ?, manual_override=2 WHERE pt_date=? AND status='pending' AND start_ts <= ? AND end_ts > ?",
                    (ts, pt_today, ts, ts),
                )
                conn.commit()
                changed = cur.rowcount
            finally:
                conn.close()
        if changed <= 0:
            raise ValueError("当前没有正在开放的申请窗口可提前开奖。")
        res = self.tick_lottery_and_audits(now=ts)
        return {"ok": True, **res}

    def grant_direct_ticket(
        self,
        discord_id: str,
        bucket_id: str,
        quota: int,
        *,
        window_idx: int = 0,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Directly issue an active single-model quota ticket (used by admin manual grant & tests)."""
        ts = time.time() if now is None else float(now)
        pt_today = pt_date_key(ts)
        did = str(discord_id).strip()
        bid = canonicalize_bucket_id(bucket_id)
        q = max(1, int(quota))
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE quota_grants SET status='returned', returned_quota=(granted_quota - used_valid), returned_eligible=(granted_quota - used_valid), updated_at=? WHERE discord_id=? AND pt_date=? AND status='active'",
                    (ts, did, pt_today),
                )
                cur = conn.execute(
                    """
                    INSERT INTO quota_grants
                    (pt_date, window_idx, discord_id, bucket_id, granted_quota, used_valid,
                     returned_quota, returned_eligible, junk_strikes, status, audit_status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 0, 0, 0, 0, 'active', 'pending', ?, ?)
                    """,
                    (pt_today, int(window_idx), did, bid, q, ts, ts),
                )
                gid = int(cur.lastrowid or 0)
                conn.commit()
                return {"id": gid, "pt_date": pt_today, "discord_id": did, "bucket_id": bid, "granted_quota": q}
            finally:
                conn.close()

    @staticmethod
    def _record_arena_event(conn, day, idx, did, ts, *, bucket=None, quota=0):
        old = conn.execute("""SELECT bucket_id, requested_quota FROM lottery_applications
            WHERE pt_date=? AND window_idx=? AND discord_id=? AND status='pending'""",
            (day, idx, did)).fetchone()
        previous, prior = old if old else ("", 0)
        if bucket is None:
            if not old:
                return
            kind, bucket, quota = "cancel", previous, prior
        elif not old:
            kind = "apply"
        elif previous != bucket:
            kind = "switch"
        elif quota != prior:
            kind = "update"
        else:
            return
        conn.execute("""INSERT INTO lottery_arena_events
            (event_id, pt_date, window_idx, discord_id, kind, bucket_id, from_bucket_id,
             requested_quota, prev_quota, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, day, idx, did, kind, bucket, previous if kind == "switch" else "",
             quota, prior, ts))
        conn.execute("DELETE FROM lottery_arena_events WHERE created_at<?", (ts-7*86400,))

    def submit_or_update_lottery_application(
        self,
        discord_id: str,
        bucket_id: str,
        requested_quota: int,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        if not self.is_lottery_mode_enabled():
            raise ValueError("当前站点未开启分时抽签模式。")
        if self.is_maintenance_closed():
            raise ValueError(self.get_maintenance_message())

        did = str(discord_id).strip()
        bid = canonicalize_bucket_id(bucket_id)
        q_req = int(requested_quota)
        pt_today = pt_date_key(ts)
        cfg = self.get_lottery_config()
        buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
        b_map = {b["id"]: b for b in buckets}
        if bid not in b_map:
            raise ValueError(f"不支持的模型系列: {bid}")
        b_spec = b_map[bid]
        min_c = int(b_spec["min_claim"])
        max_c = int(b_spec["max_claim"])
        if q_req < min_c or q_req > max_c:
            raise ValueError(f"「{b_spec['display_name']}」单次申请份额须在 {min_c} ~ {max_c} 次之间。")

        caps_map = self._load_cached_upstream_caps()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if urow is None:
                    raise ValueError("用户不存在，请重新登录。")
                user = self._row_to_discord_user(urow, now=ts)
                if user["is_banned"] or user["guild_status"] != "active":
                    raise ValueError("你的账号当前处于受限状态，无法参与申领。")
                if not user["activation_active"]:
                    raise ValueError("你的门户饭票周期已到期，请先点击「一键续期」后再报名。")
                if user["application_frozen"]:
                    reason = user["freeze_reason"] or f"累计违规惩罚已达 {user['penalty_stacks']} 层"
                    raise ValueError(f"你的申请窗口权限已被冻结（{reason}），请通过门户下方申诉渠道提交申诉。")

                active_g = conn.execute(
                    """
                    SELECT * FROM quota_grants
                    WHERE discord_id=? AND pt_date=? AND status='active'
                      AND (granted_quota - returned_quota - used_valid) > 0
                    LIMIT 1
                    """,
                    (did, pt_today),
                ).fetchone()
                if active_g is not None:
                    rem_g = int(active_g["granted_quota"]) - int(active_g["returned_quota"]) - int(active_g["used_valid"])
                    raise ValueError(
                        f"你手里仍持有未用完的「{active_g['bucket_id']}」额度（剩余 {rem_g} 次），用完或主动退回后才能在后续窗口申请新模型。"
                    )

                w_row = conn.execute(
                    """
                    SELECT * FROM lottery_windows
                    WHERE pt_date=? AND status='pending' AND start_ts <= ? AND end_ts > ?
                    ORDER BY start_ts DESC, window_idx ASC LIMIT 1
                    """,
                    (pt_today, ts, ts),
                ).fetchone()
                if w_row is None:
                    raise ValueError("当前不在申请开放窗口期内，请留意门户下一锅开窗倒计时。")

                w_idx = int(w_row["window_idx"])
                already_won_this_win = conn.execute(
                    "SELECT id FROM quota_grants WHERE discord_id=? AND pt_date=? AND window_idx=? LIMIT 1",
                    (did, pt_today, w_idx),
                ).fetchone()
                if already_won_this_win is not None:
                    raise ValueError("你在本窗口已领取过一次，请等待下一锅开放。")

                reg_cnt_row = conn.execute(
                    "SELECT COUNT(*) FROM lottery_windows WHERE pt_date=? AND is_bonus=0",
                    (pt_today,),
                ).fetchone()
                num_reg = max(1, int(reg_cnt_row[0] or 4))
                pools = self._compute_window_bucket_pools_locked(
                    conn,
                    pt_day=pt_today,
                    window_idx=w_idx,
                    is_bonus=bool(w_row["is_bonus"]),
                    num_regular_windows=num_reg,
                    buckets=buckets,
                    caps_map=caps_map,
                    safety_ratio=cfg["pool_safety_ratio"], ts=ts,
                )
                avail = pools.get(bid, {}).get("available", 0)
                if avail < min_c:
                    raise ValueError(
                        f"「{b_spec['display_name']}」本锅可用池仅剩 {avail} 次（低于最低起申线 {min_c} 次），将自动合并至下一锅，请换选其他模型。"
                    )
                if q_req > avail:
                    raise ValueError(
                        f"「{b_spec['display_name']}」本锅可用池共 {avail} 次，请将申请次数调低至 {min_c} ~ {avail} 次之间。"
                    )

                w_preview = compute_applicant_weight(
                    requested_quota=q_req,
                    min_claim=min_c,
                    alpha=cfg["weight_alpha"],
                    loss_streak=user["daily_loss_streak"],
                    pity_multiplier=cfg["pity_multiplier"],
                    penalty_stacks=user["penalty_stacks"],
                    penalty_factor=cfg["penalty_factor"],
                )
                self._record_arena_event(conn, pt_today, w_idx, did, ts, bucket=bid, quota=q_req)
                conn.execute(
                    """
                    INSERT INTO lottery_applications
                    (pt_date, window_idx, discord_id, bucket_id, requested_quota, weight_preview, status, note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', '', ?, ?)
                    ON CONFLICT(pt_date, window_idx, discord_id) DO UPDATE SET
                        bucket_id=excluded.bucket_id,
                        requested_quota=excluded.requested_quota,
                        weight_preview=excluded.weight_preview,
                        status='pending',
                        note='',
                        updated_at=excluded.updated_at
                    """,
                    (pt_today, w_idx, did, bid, q_req, round(w_preview, 4), ts, ts),
                )
                conn.commit()
            finally:
                conn.close()
        return {
            "ok": True,
            "message": f"已登记第 {w_idx} 锅「{b_spec['display_name']}」{q_req} 次抽签志愿（关窗截止自动摇号开奖，截止前可随时修改）。",
            "window_idx": w_idx,
            "bucket_id": bid,
            "requested_quota": q_req,
            "weight_preview": round(w_preview, 4),
        }

    def cancel_lottery_application(self, discord_id: str, *, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        pt_today = pt_date_key(ts)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                w_row = conn.execute(
                    """
                    SELECT window_idx FROM lottery_windows
                    WHERE pt_date=? AND status='pending' AND start_ts <= ? AND end_ts > ?
                    ORDER BY start_ts DESC, window_idx ASC LIMIT 1
                    """,
                    (pt_today, ts, ts),
                ).fetchone()
                if w_row is None:
                    raise ValueError("当前申请窗口已关闭，无法撤回。")
                self._record_arena_event(conn, pt_today, w_row["window_idx"], did, ts)
                cur = conn.execute(
                    """
                    UPDATE lottery_applications
                    SET status='cancelled', updated_at=?
                    WHERE pt_date=? AND window_idx=? AND discord_id=? AND status='pending'
                    """,
                    (ts, pt_today, int(w_row["window_idx"]), did),
                )
                if cur.rowcount:
                    self.peer.tombstone(conn, "lottery_app", f"{pt_today}:{w_row['window_idx']}:{did}", ts)
                conn.commit()
                if cur.rowcount <= 0:
                    raise ValueError("当前窗口没有待开奖的申请单。")
                return {"ok": True, "message": "已撤回本锅抽签申请。"}
            finally:
                conn.close()

    def release_active_grant(self, discord_id: str, *, now: float | None = None) -> dict[str, Any]:
        """Voluntarily return remaining unused quota back to the daily pool."""
        ts = time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        pt_today = pt_date_key(ts)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                g_row = conn.execute(
                    """
                    SELECT * FROM quota_grants
                    WHERE discord_id=? AND pt_date=? AND status='active'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (did, pt_today),
                ).fetchone()
                if g_row is None:
                    raise ValueError("当前没有正在持有的有效模型额度。")
                gid = int(g_row["id"])
                if self._inflight_grants.get(gid, 0) > 0:
                    raise ValueError("当前有正在生成中的请求尚未结束，请等待对话完成后再退回。")
                rem = max(0, int(g_row["granted_quota"]) - int(g_row["returned_quota"]) - int(g_row["used_valid"]))
                if rem <= 0:
                    conn.execute("UPDATE quota_grants SET status='exhausted', updated_at=? WHERE id=?", (ts, gid))
                    conn.commit()
                    return {"ok": True, "returned": 0, "exempt": True, "message": "额度已用完，无需退回。"}

                later_win = conn.execute(
                    "SELECT 1 FROM lottery_windows WHERE pt_date=? AND status='pending' AND end_ts > ? LIMIT 1",
                    (pt_today, ts),
                ).fetchone()
                eligible = later_win is not None
                new_ret = int(g_row["returned_quota"]) + rem
                new_elig = int(g_row["returned_eligible"]) + (rem if eligible else 0)
                conn.execute(
                    """
                    UPDATE quota_grants
                    SET status='returned', returned_quota=?, returned_eligible=?, updated_at=?
                    WHERE id=?
                    """,
                    (new_ret, new_elig, ts, gid),
                )
                conn.commit()
                msg = (
                    f"已退回剩余 {rem} 次额度，该份额已并入后续窗口总池且免计浪费度。"
                    if eligible
                    else f"已退回剩余 {rem} 次额度（注意：今日所有开锅窗口均已结束，尾盘退回不豁免日结浪费度核算）。"
                )
                return {"ok": True, "returned": rem, "exempt": eligible, "message": msg}
            finally:
                conn.close()

    def submit_penalty_appeal(self, discord_id: str, user_reason: str, *, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        did = str(discord_id).strip()
        reason = (user_reason or "").strip()
        if len(reason) < 6:
            raise ValueError("请填写至少 6 个字的申诉情况说明。")
        if len(reason) > 800:
            reason = reason[:800]

        with self._lock:
            conn = self._connect()
            try:
                urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                if urow is None:
                    raise ValueError("用户不存在。")
                stacks = int(urow["penalty_stacks"] or 0)
                frozen = bool(urow["application_frozen"] or stacks >= FREEZE_PENALTY_STACKS)
                if stacks <= 0 and not frozen:
                    raise ValueError("你的账号当前没有任何惩罚 DEBUFF 或限制，无需提交申诉。")

                pending = conn.execute(
                    "SELECT id FROM penalty_appeals WHERE discord_id=? AND status='pending' LIMIT 1",
                    (did,),
                ).fetchone()
                if pending is not None:
                    raise ValueError("你已有 1 条正在等待管理员审核的申诉工单，请耐心等待处理结果。")

                ev_rows = conn.execute(
                    "SELECT reason_code, delta_stacks, stacks_after, snapshot, created_at FROM penalty_events WHERE discord_id=? ORDER BY id DESC LIMIT 8",
                    (did,),
                ).fetchall()
                snap = [
                    {
                        "reason_code": r["reason_code"],
                        "delta_stacks": int(r["delta_stacks"]),
                        "stacks_after": int(r["stacks_after"]),
                        "snapshot": r["snapshot"],
                        "created_at": float(r["created_at"]),
                    }
                    for r in ev_rows
                ]
                cur = conn.execute(
                    """
                    INSERT INTO penalty_appeals
                    (uid, discord_id, stacks_at_submit, frozen_at_submit, user_reason, events_snapshot_json, status, admin_reply, resolved_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', '', 0, ?)
                    """,
                    (uuid.uuid4().hex, did, stacks, 1 if frozen else 0, reason, _json_dumps(snap), ts),
                )
                conn.commit()
                return {
                    "ok": True,
                    "appeal_id": int(cur.lastrowid or 0),
                    "message": "申诉已提交，管理员审核后结果将直接显示在门户页。",
                }
            finally:
                conn.close()

    def list_penalty_appeals(
        self,
        *,
        status: str = "all",
        discord_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status and status != "all":
            clauses.append("a.status = ?")
            params.append(status)
        if discord_id:
            clauses.append("a.discord_id = ?")
            params.append(discord_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 300))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"""
                    SELECT a.*, u.username, u.global_name, u.penalty_stacks AS current_stacks, u.application_frozen AS current_frozen
                    FROM penalty_appeals a
                    LEFT JOIN discord_users u ON u.discord_id = a.discord_id
                    {where}
                    ORDER BY CASE WHEN a.status='pending' THEN 0 ELSE 1 END ASC, a.created_at DESC
                    LIMIT ?
                    """,
                    (*params, lim),
                ).fetchall()
                return [
                    {
                        "id": int(r["id"]),
                        "discord_id": r["discord_id"],
                        "username": r["username"] or "",
                        "global_name": r["global_name"] or r["discord_id"],
                        "stacks_at_submit": int(r["stacks_at_submit"]),
                        "frozen_at_submit": bool(r["frozen_at_submit"]),
                        "current_stacks": int(r["current_stacks"] or 0),
                        "current_frozen": bool(r["current_frozen"] or int(r["current_stacks"] or 0) >= FREEZE_PENALTY_STACKS),
                        "user_reason": r["user_reason"],
                        "events_snapshot": _json_loads(r["events_snapshot_json"], []),
                        "status": r["status"],
                        "admin_reply": r["admin_reply"],
                        "resolved_at": float(r["resolved_at"] or 0.0),
                        "created_at": float(r["created_at"]),
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def resolve_penalty_appeal(
        self,
        appeal_id: int,
        *,
        decision: str,
        reduce_by: int = 1,
        admin_reply: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        pt_today = pt_date_key(ts)
        dec = (decision or "").strip().lower()
        if dec not in ("clear", "reduce", "reject"):
            raise ValueError("decision 必须为 clear / reduce / reject")
        reply = (admin_reply or "").strip()[:500]

        with self._lock:
            conn = self._connect()
            try:
                arow = conn.execute("SELECT * FROM penalty_appeals WHERE id=?", (int(appeal_id),)).fetchone()
                if arow is None:
                    raise ValueError("申诉工单不存在")
                did = str(arow["discord_id"])
                urow = conn.execute("SELECT penalty_stacks FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                cur_stacks = int(urow["penalty_stacks"] or 0) if urow else 0

                if dec == "clear":
                    new_status = "approved"
                    if urow is not None:
                        conn.execute(
                            "UPDATE discord_users SET penalty_stacks=0, application_frozen=0, freeze_reason='', updated_at=? WHERE discord_id=?",
                            (ts, did),
                        )
                        conn.execute(
                            "INSERT INTO penalty_events (uid, discord_id, pt_date, reason_code, delta_stacks, stacks_after, snapshot, created_at) VALUES (?, ?, ?, 'appeal_resolved', ?, 0, ?, ?)",
                            (uuid.uuid4().hex, did, pt_today, -cur_stacks, f"申诉通过：已清零全部惩罚并恢复申请资格。{reply}", ts),
                        )
                elif dec == "reduce":
                    new_status = "reduced"
                    step = max(1, int(reduce_by))
                    if urow is not None:
                        self._apply_penalty_delta_locked(
                            conn,
                            discord_id=did,
                            pt_date=pt_today,
                            reason_code="appeal_resolved",
                            delta_stacks=-step,
                            snapshot=f"申诉部分减免：减轻 {step} 层惩罚。{reply}",
                            ts=ts,
                        )
                else:
                    new_status = "rejected"

                conn.execute(
                    "UPDATE penalty_appeals SET status=?, admin_reply=?, resolved_at=? WHERE id=?",
                    (new_status, reply, ts, int(appeal_id)),
                )
                conn.commit()
            finally:
                conn.close()
        items = self.list_penalty_appeals(discord_id=did, limit=5)
        matched = next((x for x in items if x["id"] == int(appeal_id)), None)
        return {"ok": True, "appeal": matched, "user": self.get_discord_user(did)}

    def get_portal_lottery_state(self, discord_id: str | None = None, *, now: float | None = None) -> dict[str, Any]:
        """Return complete 4-window schedule, live pool congestion, draw seeds, and personal grant/penalty/appeal state."""
        ts = time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = pt_date_key(ts)
        cfg = self.get_lottery_config()
        buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
        b_name_map = {b["id"]: b["display_name"] for b in buckets}
        caps_map = self._load_cached_upstream_caps()

        with self._lock:
            conn = self._connect()
            try:
                w_rows = self._ensure_day_windows_locked(conn, pt_today, cfg, ts)
                conn.commit()
                reg_cnt = max(1, sum(1 for r in w_rows if not int(r["is_bonus"] or 0)))

                windows_out: list[dict[str, Any]] = []
                current_open: dict[str, Any] | None = None
                next_upcoming: dict[str, Any] | None = None

                for r in w_rows:
                    w_idx = int(r["window_idx"])
                    s_ts = float(r["start_ts"])
                    e_ts = float(r["end_ts"])
                    st_db = str(r["status"])
                    if st_db == "settled" or ts >= e_ts:
                        live_state = "closed"
                    elif ts >= s_ts:
                        live_state = "open"
                    else:
                        live_state = "upcoming"
                    item = {
                        "window_idx": w_idx,
                        "label_bjt": r["label_bjt"],
                        "is_bonus": bool(r["is_bonus"]),
                        "start_ts": s_ts,
                        "end_ts": e_ts,
                        "state": live_state,
                        "settled": st_db == "settled",
                        "seed_hash": r["seed_hash"],
                        "server_seed": r["server_seed"] if st_db == "settled" else None,
                        "summary": _json_loads(r["summary_json"], {}),
                        "remaining_seconds": max(0, int(e_ts - ts)) if live_state == "open" else 0,
                        "seconds_until_open": max(0, int(s_ts - ts)) if live_state == "upcoming" else 0,
                    }
                    windows_out.append(item)
                    # A manually opened window can overlap the automatic schedule.
                    if live_state == "open" and (current_open is None or s_ts > current_open["start_ts"]):
                        current_open = item
                    elif live_state == "upcoming" and next_upcoming is None:
                        next_upcoming = item

                day_settled = current_open is None and next_upcoming is None
                target_win = current_open or next_upcoming or (windows_out[-1] if windows_out else None)
                t_idx = int(target_win["window_idx"]) if target_win else 1
                t_bonus = bool(target_win["is_bonus"]) if target_win else False
                pools_calc = self._compute_window_bucket_pools_locked(
                    conn,
                    pt_day=pt_today,
                    window_idx=t_idx,
                    is_bonus=t_bonus,
                    num_regular_windows=reg_cnt,
                    buckets=buckets,
                    caps_map=caps_map,
                    safety_ratio=cfg["pool_safety_ratio"], ts=ts,
                )

                agg_rows = conn.execute(
                    """
                    SELECT bucket_id, COUNT(*) AS cnt, COALESCE(SUM(requested_quota), 0) AS req_sum
                    FROM lottery_applications
                    WHERE pt_date=? AND window_idx=? AND status='pending'
                    GROUP BY bucket_id
                    """,
                    (pt_today, t_idx),
                ).fetchall()
                agg_map = {str(r["bucket_id"]): (int(r["cnt"] or 0), int(r["req_sum"] or 0)) for r in agg_rows}

                pools_out = []
                for b in buckets:
                    bid = b["id"]
                    pinfo = pools_calc[bid]
                    avail = pinfo["daily_remaining" if day_settled else "available"]
                    app_cnt, req_sum = agg_map.get(bid, (0, 0))
                    min_c = int(b["min_claim"])
                    max_c = int(b["max_claim"])
                    if day_settled:
                        reason = "day_settled"
                    elif avail < min_c:
                        reason = "insufficient_pool"
                    else:
                        reason = "open" if current_open is not None else "upcoming_window"
                    demand_ratio = round(req_sum / float(avail), 2) if avail > 0 else (99.0 if req_sum > 0 else 0.0)
                    pools_out.append(
                        {
                            "id": bid,
                            "display_name": b["display_name"],
                            "min_claim": min_c,
                            "max_claim": max_c,
                            "effective_max_claim": min(max_c, avail) if not day_settled and avail >= min_c else 0,
                            "raw_upstream_cap": pinfo["raw_daily"],
                            "manual_reserved_quota": pinfo["manual_reserved"],
                            "daily_pool_remaining": pinfo["daily_remaining"],
                            "block_reason": reason,
                            "daily_pool_total": int(pinfo.get("daily_total", 0)),
                            "window_base_share": int(pinfo.get("base_share", 0)),
                            "rollover_from_prev": 0 if day_settled else pinfo["rollover"],
                            "window_pool_available": avail,
                            "applicants_count": app_cnt,
                            "requested_sum": req_sum,
                            "demand_ratio": demand_ratio,
                            "can_apply": reason == "open",
                        }
                    )

                has_later_window_today = not day_settled

                my_status: dict[str, Any] | None = None
                if discord_id:
                    did = str(discord_id).strip()
                    urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                    if urow is not None:
                        u = self._row_to_discord_user(urow, now=ts)
                        mult = (cfg["pity_multiplier"] ** u["daily_loss_streak"]) * (
                            cfg["penalty_factor"] ** u["penalty_stacks"]
                        )
                        g_row = conn.execute(
                            """
                            SELECT * FROM quota_grants
                            WHERE discord_id=? AND pt_date=? AND status='active'
                            ORDER BY id DESC LIMIT 1
                            """,
                            (did, pt_today),
                        ).fetchone()
                        active_grant = None
                        if g_row is not None:
                            eff_g = max(0, int(g_row["granted_quota"]) - int(g_row["returned_quota"]))
                            used_g = int(g_row["used_valid"])
                            rem_g = max(0, eff_g - used_g)
                            if rem_g > 0:
                                active_grant = {
                                    "id": int(g_row["id"]),
                                    "window_idx": int(g_row["window_idx"]),
                                    "bucket_id": g_row["bucket_id"],
                                    "display_name": b_name_map.get(g_row["bucket_id"], g_row["bucket_id"]),
                                    "granted_quota": eff_g,
                                    "easter_egg_quota": int(g_row["easter_egg_quota"] or 0),
                                    "used_valid": used_g,
                                    "remaining": rem_g,
                                    "junk_strikes": int(g_row["junk_strikes"] or 0),
                                    "early_return_exempt": has_later_window_today,
                                }
                        cur_app = None
                        if current_open is not None:
                            arow = conn.execute(
                                """
                                SELECT * FROM lottery_applications
                                WHERE pt_date=? AND window_idx=? AND discord_id=? AND status='pending'
                                LIMIT 1
                                """,
                                (pt_today, int(current_open["window_idx"]), did),
                            ).fetchone()
                            if arow is not None:
                                cur_app = {
                                    "window_idx": int(arow["window_idx"]),
                                    "bucket_id": arow["bucket_id"],
                                    "display_name": b_name_map.get(arow["bucket_id"], arow["bucket_id"]),
                                    "requested_quota": int(arow["requested_quota"]),
                                    "weight_preview": float(arow["weight_preview"]),
                                    "updated_at": float(arow["updated_at"]),
                                }
                        hist_apps = conn.execute(
                            """
                            SELECT window_idx, bucket_id, requested_quota, granted_quota, final_weight, status, note, updated_at
                            FROM lottery_applications
                            WHERE pt_date=? AND discord_id=? AND status != 'pending'
                            ORDER BY window_idx DESC, id DESC
                            """,
                            (pt_today, did),
                        ).fetchall()
                        pen_rows = conn.execute(
                            "SELECT reason_code, delta_stacks, stacks_after, snapshot, created_at FROM penalty_events WHERE discord_id=? ORDER BY id DESC LIMIT 6",
                            (did,),
                        ).fetchall()
                        my_status = {
                            "penalty_stacks": u["penalty_stacks"],
                            "application_frozen": u["application_frozen"],
                            "freeze_reason": u["freeze_reason"],
                            "daily_loss_streak": u["daily_loss_streak"],
                            "user_weight_multiplier": round(mult, 4),
                            "active_grant": active_grant,
                            "current_application": cur_app,
                            "today_history": [
                                {
                                    "window_idx": int(hr["window_idx"]),
                                    "bucket_id": hr["bucket_id"],
                                    "display_name": b_name_map.get(hr["bucket_id"], hr["bucket_id"]),
                                    "requested_quota": int(hr["requested_quota"]),
                                    "granted_quota": int(hr["granted_quota"]),
                                    "final_weight": float(hr["final_weight"]),
                                    "status": hr["status"],
                                    "note": hr["note"],
                                    "updated_at": float(hr["updated_at"]),
                                }
                                for hr in hist_apps
                            ],
                            "recent_penalties": [
                                {
                                    "reason_code": pr["reason_code"],
                                    "delta_stacks": int(pr["delta_stacks"]),
                                    "stacks_after": int(pr["stacks_after"]),
                                    "snapshot": pr["snapshot"],
                                    "created_at": float(pr["created_at"]),
                                }
                                for pr in pen_rows
                            ],
                            "appeals": self.list_penalty_appeals(discord_id=did, limit=3),
                        }
            finally:
                conn.close()

        return {
            "lottery_mode_enabled": cfg["enabled"],
            **quota_clock(ts),
            "server_now": ts,
            "config": cfg,
            "current_open_window": current_open,
            "next_window": next_upcoming,
            "target_pool_window_idx": t_idx,
            "has_later_window_today": has_later_window_today,
            "windows": windows_out,
            "pools": pools_out,
            "my_status": my_status,
        }

    def arena_avatar_url(self, avatar: str) -> str:
        from .discord_auth import build_discord_avatar_url
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT discord_id FROM discord_users WHERE avatar=? LIMIT 1", (avatar,)).fetchone()
        return build_discord_avatar_url(row[0], avatar) if row else ""

    def get_lottery_arena(self, viewer_did: str, *, sim_bucket: str = "", sim_quota: int = 0,
                          now: float | None = None) -> dict[str, Any]:
        from .discord_auth import build_discord_avatar_url

        ts = time.time() if now is None else now
        viewer = str(viewer_did)
        state = self.get_portal_lottery_state(viewer, now=ts)
        day, opened = state["pt_date"], state["current_open_window"]
        idx = opened["window_idx"] if opened else -1
        cfg = state["config"]
        me = state["my_status"] or {}
        names = {p["id"]: p["display_name"] for p in state["pools"]}
        # Take one read snapshot. No DB lock is held during the simulations.
        with closing(self._connect()) as conn:
            conn.execute("BEGIN")
            users = {u["discord_id"]: u for u in conn.execute("""
                SELECT discord_id, username, global_name, avatar, daily_loss_streak, loss_streak_date,
                       penalty_stacks, application_frozen, guild_status, is_banned FROM discord_users""")}
            active = {r[0] for r in conn.execute("""SELECT discord_id FROM quota_grants
                WHERE pt_date=? AND status='active' AND granted_quota>used_valid+returned_quota""", (day,))}
            pending = conn.execute("""SELECT discord_id,bucket_id,requested_quota,updated_at
                FROM lottery_applications WHERE pt_date=? AND window_idx=? AND status='pending'
                ORDER BY discord_id""", (day, idx)).fetchall()
            feed = conn.execute("""SELECT * FROM lottery_arena_events WHERE created_at BETWEEN ? AND ?
                ORDER BY created_at DESC, event_id DESC LIMIT 15""", (ts-7*86400, ts)).fetchall()
            latest = conn.execute("""SELECT pt_date,window_idx,label_bjt,settled_at,summary_json
                FROM lottery_windows w WHERE status='settled' AND EXISTS (
                    SELECT 1 FROM lottery_applications a WHERE a.pt_date=w.pt_date
                    AND a.window_idx=w.window_idx AND a.status IN ('won','lost'))
                ORDER BY settled_at DESC,pt_date DESC,window_idx DESC LIMIT 1""").fetchone()
            results = conn.execute("""SELECT discord_id,bucket_id,requested_quota,granted_quota,
                status,final_weight,weight_preview,note FROM lottery_applications WHERE pt_date=?
                AND window_idx=? AND status IN ('won','lost') ORDER BY bucket_id,discord_id""",
                (latest["pt_date"], latest["window_idx"])).fetchall() if latest else []
            history = conn.execute("""WITH ranked AS (
                SELECT discord_id,status,ROW_NUMBER() OVER (PARTITION BY discord_id
                ORDER BY pt_date DESC,window_idx DESC,id DESC) AS pos
                FROM lottery_applications WHERE status IN ('won','lost'))
                SELECT discord_id, SUM(status='won'), SUM(status='lost'),
                    COALESCE(MIN(pos) FILTER (WHERE status='lost')-1, COUNT(*)),
                    COALESCE(MIN(pos) FILTER (WHERE status='won')-1, COUNT(*))
                FROM ranked GROUP BY discord_id""").fetchall()

        def losses(did):
            u = users.get(did)
            return min(10, max(0, u["daily_loss_streak"])) if u and u["loss_streak_date"] == day else 0

        def pity(did):
            return round(cfg["pity_multiplier"] ** losses(did), 2)

        def weight(did, quota, minimum):
            return compute_applicant_weight(
                requested_quota=quota, min_claim=minimum, alpha=cfg["weight_alpha"],
                loss_streak=losses(did), pity_multiplier=cfg["pity_multiplier"],
                penalty_stacks=users[did]["penalty_stacks"], penalty_factor=cfg["penalty_factor"])

        stats = {}
        for did, won, lost, wins, losses_tail in history:
            rate = round(100 * won / (won + lost), 1)
            stats[did] = dict(won_count=won, lost_count=lost, total_settled=won+lost,
                              win_streak=wins, loss_streak=losses_tail, win_rate_pct=rate,
                              title_badge=title_badge(won, lost, wins, losses_tail, rate))

        def public(did):
            u = users.get(did)
            display = (u["global_name"] or u["username"]) if u else ""
            avatar = u["avatar"] if u else ""
            # Custom CDN paths embed the Discord ID. Only the image hash leaves the server.
            url = (f"/api/portal/lottery/arena/avatar/{avatar}" if re.fullmatch(r"(?:a_)?[0-9a-f]{32}", avatar or "")
                   else build_discord_avatar_url(did, None))
            badge = stats.get(did, {}).get("title_badge")
            return dict(is_me=did == viewer, display_name=display if display and display != did else "神秘成员",
                        avatar_url=url, title_badge=badge, title_label=(badge or {}).get("label", ""))

        def board(lucky):
            count = "won_count" if lucky else "lost_count"
            streak = "win_streak" if lucky else "loss_streak"
            def rank(did):
                x = stats[did]
                return (x[streak] >= 3, x[count], x[streak], x["win_rate_pct"] if lucky else -x["win_rate_pct"])
            ids = [did for did, info in stats.items() if info[count] and did in users and not users[did]["is_banned"]]
            return [{**public(did), **stats[did], "wins": stats[did]["won_count"], "losses": stats[did]["lost_count"],
                     "pity_boost": pity(did), "pity_mult": pity(did)}
                    for did in sorted(ids, key=rank, reverse=True)[:8]]

        viewer_pub = public(viewer)
        mine = dict(applied=False, bucket_id="", bucket_name="", requested_quota=0, weight=0.0,
                    win_prob_pct=0.0, pity_multiplier_effective=pity(viewer), pity_mult=pity(viewer),
                    user_weight_multiplier=round(pity(viewer) * (cfg["penalty_factor"] ** me.get("penalty_stacks", 0)), 4),
                    loss_streak=stats.get(viewer, {}).get("loss_streak", 0), daily_loss_streak=losses(viewer),
                    penalty_stacks=me.get("penalty_stacks", 0), title_badge=viewer_pub["title_badge"],
                    title_label=viewer_pub["title_label"])
        by_bucket = {}
        for row in pending:
            did = row["discord_id"]
            u = users.get(did)
            if (u and did not in active and not u["is_banned"] and u["guild_status"] == "active"
                    and not u["application_frozen"] and u["penalty_stacks"] < FREEZE_PENALTY_STACKS):
                by_bucket.setdefault(row["bucket_id"], []).append(dict(row))
        simulation = None
        pools = []
        for pool in state["pools"]:
            bid, minimum = pool["id"], pool["min_claim"]
            avail, maximum = pool["window_pool_available"], pool["effective_max_claim"]
            apps = by_bucket.get(bid, [])
            for app in apps:
                app["weight"] = weight(app["discord_id"], app["requested_quota"], minimum)
            odds = estimate_bucket_win_probabilities(avail, apps)
            roster = []
            for app in apps:
                did = app["discord_id"]
                details = dict(requested_quota=app["requested_quota"], weight=round(app["weight"], 6),
                               win_prob_pct=odds[did])
                roster.append({**public(did), **details, "updated_at": app["updated_at"], "pity_boost": pity(did)})
                if did == viewer:
                    mine.update(applied=True, bucket_id=bid, bucket_name=names[bid], **details)

            def preview(quota):
                if viewer not in users or not minimum <= quota <= maximum:
                    return 0.0
                return simulate_single_candidate_prob(avail, apps, viewer_did=viewer,
                    sim_quota=quota, sim_weight=weight(viewer, quota, minimum))

            demand = sum(a["requested_quota"] for a in apps)
            d_ratio = round(demand / avail, 2) if avail else (99.0 if demand else 0.0)
            pools.append({**pool, "pool_available": avail, "applicants": roster,
                          "applicants_count": len(apps), "requested_sum": demand, "total_requested": demand,
                          "demand_ratio": d_ratio, "crowding_ratio": d_ratio,
                          "entry_prob_at_min_pct": preview(minimum),
                          "entry_prob_at_mid_pct": preview((minimum+maximum)//2),
                          "can_apply": bool(pool["can_apply"] and cfg["enabled"] and not me.get("active_grant")
                                            and not me.get("application_frozen"))})
            if sim_bucket == bid and sim_quota > 0:
                valid = minimum <= sim_quota <= maximum and viewer in users
                simulation = dict(bucket_id=bid, bucket_name=names[bid], requested_quota=sim_quota,
                                  weight=round(weight(viewer, sim_quota, minimum), 6) if valid else 0.0,
                                  win_prob_pct=preview(sim_quota), valid=valid)

        bulletin = None
        if latest:
            summary = _json_loads(latest["summary_json"], {})
            draws = {}
            for row in results:
                draws.setdefault(row["bucket_id"], []).append({
                    "discord_id": row["discord_id"], "requested_quota": row["requested_quota"],
                    "weight": row["final_weight"] or row["weight_preview"]})
            chances = {}
            for bid, draw in draws.items():
                available = summary.get(bid, {}).get("pool_available")
                if available is None:
                    available = sum(r["granted_quota"] for r in results if r["bucket_id"] == bid)
                chances[bid] = estimate_bucket_win_probabilities(int(available), draw)
            participants = []
            for row in results:
                did, bid, status = row["discord_id"], row["bucket_id"], row["status"]
                chance = chances.get(bid, {}).get(did, 0.0)
                note = row["note"] or ""
                is_easter_egg = note.startswith("彩蛋")
                if is_easter_egg:
                    tag = "彩蛋加餐" if "加餐" in note else "彩蛋"
                else:
                    tag = "神抽" if status == "won" and chance < 30 else "翻车" if status == "lost" and chance > 70 else ""
                participants.append(dict(**public(did), bucket_id=bid, bucket_name=names.get(bid, bid),
                    requested_quota=row["requested_quota"], granted_quota=row["granted_quota"],
                    status=status, won=(status == "won"), pre_win_prob_pct=chance, win_prob_pct=chance,
                    highlight_tag=tag, tag=tag, is_easter_egg=is_easter_egg))
            bulletin = {k: latest[k] for k in ("pt_date", "window_idx", "label_bjt", "settled_at")}
            bulletin["window_label"] = f"第 {latest['window_idx']} 锅 ({latest['label_bjt']})" if latest["label_bjt"] else f"第 {latest['window_idx']} 锅"
            bulletin["participants"] = participants

        live_feed = []
        for row in feed:
            item = {k: row[k] for k in ("kind", "window_idx", "bucket_id", "from_bucket_id",
                                         "requested_quota", "prev_quota", "created_at")}
            item.update(public(row["discord_id"]))
            item["ts"] = row["created_at"]
            item["time_bjt"] = bjt_now(row["created_at"]).strftime("%H:%M:%S")
            b_lbl = names.get(row["bucket_id"], row["bucket_id"])
            fb_lbl = names.get(row["from_bucket_id"], row["from_bucket_id"])
            item["bucket_name"] = b_lbl
            item["from_bucket_name"] = fb_lbl
            knd = row["kind"]
            if knd == "switch" and fb_lbl:
                act_txt = f"从 {fb_lbl} 转投 {b_lbl}（申 {row['requested_quota']} 次）"
            elif knd == "update" and row["prev_quota"]:
                act_txt = f"将 {b_lbl} 申领从 {row['prev_quota']} 次改为 {row['requested_quota']} 次"
            elif knd == "cancel":
                act_txt = f"撤回了 {b_lbl} 的申请"
            else:
                act_txt = f"入锅 {b_lbl}（申 {row['requested_quota']} 次）"
            item["text"] = act_txt
            item["message"] = f"{item['display_name']} {act_txt}"
            live_feed.append(item)
        rem_sec = int(opened.get("remaining_seconds") or 0) if opened else 0
        mine["seconds_until_close"] = rem_sec
        return dict(ok=True, **quota_clock(ts), window_open=bool(opened), open_window=opened,
                    seconds_until_close=rem_sec, alpha=cfg["weight_alpha"],
                    next_window=state["next_window"], config={k: cfg[k] for k in
                    ("weight_alpha", "pity_multiplier", "penalty_factor")}, my_state=mine,
                    simulation=simulation, sim=simulation,
                    sim_win_prob_pct=(simulation["win_prob_pct"] if simulation else None),
                    pools=pools, live_feed=live_feed, latest_settlement=bulletin,
                    leaderboards={"lucky": board(True), "unlucky": board(False)})

    def get_admin_lottery_activity(self, *, now: float | None = None) -> dict[str, Any]:
        """Return today's lottery state plus recent applications and active grants for Admin inspection."""
        ts = time.time() if now is None else float(now)
        state = self.get_portal_lottery_state(None, now=ts)
        pt_today = state["pt_date"]
        with self._lock:
            conn = self._connect()
            try:
                apps = conn.execute(
                    """
                    SELECT a.*, u.username, u.global_name, u.penalty_stacks
                    FROM lottery_applications a
                    LEFT JOIN discord_users u ON u.discord_id = a.discord_id
                    WHERE a.pt_date = ?
                    ORDER BY a.window_idx DESC, a.updated_at DESC
                    LIMIT 150
                    """,
                    (pt_today,),
                ).fetchall()
                grants = conn.execute(
                    """
                    SELECT g.*, u.username, u.global_name
                    FROM quota_grants g
                    LEFT JOIN discord_users u ON u.discord_id = g.discord_id
                    WHERE g.pt_date = ?
                    ORDER BY g.id DESC
                    LIMIT 150
                    """,
                    (pt_today,),
                ).fetchall()
            finally:
                conn.close()
        return {
            **state,
            "today_applications": [
                {
                    "id": int(r["id"]),
                    "window_idx": int(r["window_idx"]),
                    "discord_id": r["discord_id"],
                    "username": r["username"] or "",
                    "global_name": r["global_name"] or r["discord_id"],
                    "penalty_stacks": int(r["penalty_stacks"] or 0),
                    "bucket_id": r["bucket_id"],
                    "requested_quota": int(r["requested_quota"]),
                    "weight_preview": float(r["weight_preview"]),
                    "final_weight": float(r["final_weight"]),
                    "granted_quota": int(r["granted_quota"]),
                    "status": r["status"],
                    "updated_at": float(r["updated_at"]),
                }
                for r in apps
            ],
            "today_grants": [
                {
                    "id": int(r["id"]),
                    "window_idx": int(r["window_idx"]),
                    "discord_id": r["discord_id"],
                    "username": r["username"] or "",
                    "global_name": r["global_name"] or r["discord_id"],
                    "bucket_id": r["bucket_id"],
                    "granted_quota": int(r["granted_quota"]),
                    "used_valid": int(r["used_valid"]),
                    "returned_quota": int(r["returned_quota"]),
                    "returned_eligible": int(r["returned_eligible"]),
                    "junk_strikes": int(r["junk_strikes"] or 0),
                    "status": r["status"],
                    "updated_at": float(r["updated_at"]),
                }
                for r in grants
            ],
        }

    def check_non_gen_key_access(
        self,
        key_row: dict[str, Any],
        *,
        client_ua: str | None = None,
        client_ip: str = "",
        now: float | None = None,
    ) -> tuple[bool, int, str, str, dict[str, Any]]:
        """Validate key status, ban, guild membership, activation lease, and UA for non-generation endpoints (e.g. /v1/models)."""
        ts = time.time() if now is None else float(now)
        if key_row.get("owner_type") == "discord" and self.is_maintenance_closed():
            return False, 503, "site_maintenance", self.get_maintenance_message(), {}
        if not key_row.get("enabled", True):
            return False, 403, "key_disabled", "该 API 密钥已被停用。", {}
        if key_row.get("expires_at") is not None and ts >= float(key_row["expires_at"]):
            return False, 403, "key_expired", "该 API 密钥已过期。", {}
        policy = self.resolve_effective_policy(key_row, now=ts)
        if policy.get("is_banned"):
            reason = f"（{policy['ban_reason']}）" if policy.get("ban_reason") else ""
            return False, 403, "account_banned", f"你的社区账号已被限制使用公益站{reason}。", policy
        if policy.get("guild_status") != "active":
            reason = f"（{policy['revoke_reason']}）" if policy.get("revoke_reason") else ""
            return (
                False,
                403,
                "guild_revoked",
                f"你的社区成员或验证身份组状态已失效{reason}，请回门户重新通过 Discord 登录核验。",
                policy,
            )
        if not policy.get("lease_active", True):
            return (
                False,
                403,
                "activation_expired",
                f"你的小锅饭饭票已满 {policy['cycle_days']} 天未续期，请回公益门户登录一键续期（API Key 无需更换）。",
                policy,
            )
        if client_ua is not None:
            ua_v = self.check_and_record_client_ua(key_row, client_ua, client_ip=client_ip, now=ts)
            if not ua_v.allowed:
                return (
                    False,
                    403,
                    "client_ua_blocked",
                    "当前客户端被防贩子/防脚本安全策略拦截，请使用 SillyTavern 酒馆客户端直连调用，禁止接入二次转发聚合器或批跑脚本。",
                    policy,
                )
        return True, 200, "", "", policy

    def acquire_quota_slot(
        self,
        api_key: str,
        model: str,
        *,
        now: float | None = None,
        check_rpm: bool = True,
        client_ua: str | None = None,
        client_ip: str = "",
        request_body: bytes = b"",
        protocol: str = "openai",
    ) -> AccessDecision:
        """Validate Key, permissions, guild status, lease, UA, lottery grant, anti-junk, RPM, and reserve 1 slot."""
        ts = time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        norm_ua_for_log = normalize_ua(client_ua) if client_ua is not None else ""
        key_row = self.get_key_by_value(api_key)
        if key_row is None:
            return AccessDecision(
                allowed=False,
                status_code=401,
                error_type="authentication_error",
                message="无效的 API 密钥，请先前往公益门户通过 Discord 登录领取。",
            )
        if not key_row.get("enabled", True):
            return AccessDecision(
                allowed=False,
                status_code=403,
                error_type="key_disabled",
                message="该 API 密钥已被管理员停用。",
                key_row=key_row,
            )
        if key_row.get("expires_at") is not None and ts >= float(key_row["expires_at"]):
            return AccessDecision(
                allowed=False,
                status_code=403,
                error_type="key_expired",
                message="该 API 密钥已过期。",
                key_row=key_row,
            )
        if key_row.get("owner_type") == "discord" and self.is_maintenance_closed():
            return AccessDecision(
                allowed=False,
                status_code=503,
                error_type="site_maintenance",
                message=self.get_maintenance_message(),
                key_row=key_row,
            )

        policy = self.resolve_effective_policy(key_row, now=ts)
        if policy["is_banned"]:
            reason = f"（{policy['ban_reason']}）" if policy["ban_reason"] else ""
            return AccessDecision(
                allowed=False,
                status_code=403,
                error_type="account_banned",
                message=f"你的社区账号已被限制使用公益站{reason}。",
                key_row=key_row,
                policy=policy,
            )
        if policy.get("guild_status") != "active":
            reason = f"（{policy['revoke_reason']}）" if policy.get("revoke_reason") else ""
            return AccessDecision(
                allowed=False,
                status_code=403,
                error_type="guild_revoked",
                message=f"你的社区成员或验证身份组状态已失效{reason}，请回门户重新通过 Discord 登录核验。",
                key_row=key_row,
                policy=policy,
            )
        if not policy.get("lease_active", True):
            return AccessDecision(
                allowed=False,
                status_code=403,
                error_type="activation_expired",
                message=f"你的小锅饭饭票已满 {policy['cycle_days']} 天未续期，请回公益门户登录点击「一键续期」后继续使用（API Key 无需更换）。",
                key_row=key_row,
                policy=policy,
            )

        ua_flagged = False
        if client_ua is not None:
            ua_v = self.check_and_record_client_ua(key_row, client_ua, client_ip=client_ip, now=ts)
            ua_flagged = ua_v.flagged
            norm_ua_for_log = ua_v.normalized_ua
            if not ua_v.allowed:
                return AccessDecision(
                    allowed=False,
                    status_code=403,
                    error_type="client_ua_blocked",
                    message="当前客户端被防贩子/防脚本安全策略拦截，请使用 SillyTavern 酒馆客户端直连调用，禁止接入二次转发聚合器或批跑脚本。",
                    ua_flagged=True,
                    key_row=key_row,
                    policy=policy,
                )

        buckets = policy["buckets"]
        model = model.strip()
        bucket_id = resolve_bucket(model, buckets)
        if bucket_id == "other" and is_google_family_model(model):
            return AccessDecision(
                allowed=False, status_code=400, error_type="model_retired",
                message=MODEL_RETIRED_MESSAGE, key_row=key_row, policy=policy,
            )
        if not is_model_allowed(model, policy["allowed_models"], buckets):
            return AccessDecision(
                allowed=False,
                status_code=403,
                error_type="model_not_allowed",
                message=f"当前密钥无权调用模型「{model}」。",
                key_row=key_row,
                policy=policy,
            )

        subject_id = policy["subject_id"]

        if check_rpm:
            rpm_ok, _rem, retry_after = self.rpm_limiter.check_and_hit(
                subject_id, policy["rpm_limit"], now=ts
            )
            if not rpm_ok:
                return AccessDecision(
                    allowed=False,
                    status_code=429,
                    error_type="rpm_limit_exceeded",
                    message=f"请求过于频繁（上限 {policy['rpm_limit']} 次/分钟），请 {retry_after} 秒后重试。",
                    retry_after=retry_after,
                    bucket_id=bucket_id,
                    key_row=key_row,
                    policy=policy,
                )

        pt_day = pt_date_key(ts)
        is_external_non_google = (bucket_id == "other" and not is_google_family_model(model))
        is_discord_lottery = (
            key_row.get("owner_type") == "discord"
            and bool(key_row.get("discord_id"))
            and self.is_lottery_mode_enabled()
            and not is_external_non_google
        )
        reserved_grant_id: int | None = None

        if is_discord_lottery:
            did = str(key_row["discord_id"])
            junk_res = (
                inspect_request_for_junk(
                    request_body,
                    protocol=protocol,
                    subject_id=subject_id,
                    now=ts,
                )
                if request_body
                else None
            )
            b_disp_map = {b["id"]: b["display_name"] for b in buckets}
            with self._lock:
                conn = self._connect()
                try:
                    g_row = conn.execute(
                        """
                        SELECT * FROM quota_grants
                        WHERE discord_id=? AND pt_date=? AND status='active'
                        ORDER BY id DESC LIMIT 1
                        """,
                        (did, pt_day),
                    ).fetchone()
                    if g_row is None:
                        w_sched = self.get_setting("lottery_window_times_bjt", DEFAULT_WINDOW_TIMES_BJT)
                        return AccessDecision(
                            allowed=False,
                            status_code=403,
                            error_type="no_active_claim",
                            message=f"当前尚未持有今日中签模型额度，请在开锅窗口期（北京时间 {w_sched}）前往门户申请抽签。",
                            bucket_id=bucket_id,
                            key_row=key_row,
                            policy=policy,
                        )
                    gid = int(g_row["id"])
                    g_bid = str(g_row["bucket_id"])
                    eff_limit = max(0, int(g_row["granted_quota"]) - int(g_row["returned_quota"]))
                    used_v = int(g_row["used_valid"])
                    inflight_g = self._inflight_grants.get(gid, 0)
                    rem_g = max(0, eff_limit - used_v - inflight_g)

                    if g_bid != bucket_id:
                        g_name = b_disp_map.get(g_bid, g_bid)
                        return AccessDecision(
                            allowed=False,
                            status_code=403,
                            error_type="model_not_claimed",
                            message=f"你当前中签持有的模型系列为「{g_name}」（剩余 {rem_g} 次），无法调用「{model}」，请在酒馆切换为已中签模型。",
                            bucket_id=bucket_id,
                            used=used_v,
                            limit=eff_limit,
                            key_row=key_row,
                            policy=policy,
                        )

                    if junk_res is not None and junk_res.is_junk_strike:
                        strikes = int(g_row["junk_strikes"] or 0) + 1
                        self.peer.bump(conn, "quota_grant", gid, ts, a=0, b=1)
                        if strikes >= JUNK_STRIKE_LIMIT:
                            conn.execute(
                                "UPDATE quota_grants SET junk_strikes=?, status='revoked_junk', audit_status='already_penalized_junk', updated_at=? WHERE id=?",
                                (strikes, ts, gid),
                            )
                            new_stacks = self._apply_penalty_delta_locked(
                                conn,
                                discord_id=did,
                                pt_date=pt_day,
                                reason_code="junk_abuse",
                                delta_stacks=2,
                                snapshot=f"{pt_day} 持「{g_bid}」饭票期间连续 {strikes} 次触发无意义刷次数特征（{junk_res.reason}），当场作废剩余额度并叠加 2 层 DEBUFF",
                                ts=ts,
                            )
                            conn.commit()
                            return AccessDecision(
                                allowed=False,
                                status_code=403,
                                error_type="junk_abuse_blocked",
                                message=f"检测到连续发送无意义文本或异常参数恶意消耗额度（{junk_res.reason}），当前饭票已作废并叠加 2 层惩罚 DEBUFF（当前 {new_stacks} 层）。如有异议请前往门户提交申诉。",
                                bucket_id=bucket_id,
                                used=used_v,
                                limit=eff_limit,
                                key_row=key_row,
                                policy=policy,
                            )
                        else:
                            conn.execute(
                                "UPDATE quota_grants SET junk_strikes=?, updated_at=? WHERE id=?",
                                (strikes, ts, gid),
                            )
                            conn.commit()

                    if used_v + inflight_g >= eff_limit:
                        if inflight_g == 0 and used_v >= eff_limit:
                            conn.execute(
                                "UPDATE quota_grants SET status='exhausted', updated_at=? WHERE id=?",
                                (ts, gid),
                            )
                            conn.commit()
                        sec_left = seconds_until_pt_midnight(ts)
                        return AccessDecision(
                            allowed=False,
                            status_code=429,
                            error_type="grant_quota_exhausted",
                            message=f"本轮中签的「{b_disp_map.get(g_bid, g_bid)}」额度已全部用完（{used_v} / {eff_limit}），可在下一锅开窗时前往门户重新申请。",
                            retry_after=sec_left,
                            bucket_id=bucket_id,
                            used=used_v,
                            limit=eff_limit,
                            key_row=key_row,
                            policy=policy,
                        )

                    self._inflight_grants[gid] = inflight_g + 1
                    self._inflight[(subject_id, pt_day, bucket_id)] = (
                        self._inflight.get((subject_id, pt_day, bucket_id), 0) + 1
                    )
                    self._inflight_total[(subject_id, pt_day)] = (
                        self._inflight_total.get((subject_id, pt_day), 0) + 1
                    )
                    self._inflight_lifetime[key_row["id"]] = (
                        self._inflight_lifetime.get(key_row["id"], 0) + 1
                    )
                    reserved_grant_id = gid
                    used_bucket = used_v
                    bucket_limit = eff_limit
                finally:
                    conn.close()
        else:
            with self._lock:
                conn = self._connect()
                try:
                    # 1. Lifetime total limit (typically for manual keys)
                    total_limit = int(key_row.get("total_limit", UNLIMITED))
                    if total_limit != UNLIMITED:
                        fresh_row = conn.execute(
                            "SELECT total_used FROM api_keys WHERE id = ?", (key_row["id"],)
                        ).fetchone()
                        lifetime_used = int(fresh_row["total_used"]) if fresh_row else int(key_row["total_used"])
                        in_flight_life = self._inflight_lifetime.get(key_row["id"], 0)
                        if lifetime_used + in_flight_life >= total_limit:
                            return AccessDecision(
                                allowed=False,
                                status_code=429,
                                error_type="total_quota_exceeded",
                                message=f"该密钥总调用次数已用完（{lifetime_used} / {total_limit}）。",
                                bucket_id=bucket_id,
                                used=lifetime_used,
                                limit=total_limit,
                                key_row=key_row,
                                policy=policy,
                            )

                    # 2. Daily total limit (PT day)
                    daily_total_limit = int(policy["daily_total_limit"])
                    if daily_total_limit != UNLIMITED:
                        trow = conn.execute(
                            "SELECT success_count FROM daily_usage WHERE subject_id=? AND pt_date=? AND bucket_id='__total__'",
                            (subject_id, pt_day),
                        ).fetchone()
                        used_total = int(trow["success_count"]) if trow else 0
                        inflight_total = self._inflight_total.get((subject_id, pt_day), 0)
                        if used_total + inflight_total >= daily_total_limit:
                            sec_left = seconds_until_pt_midnight(ts)
                            return AccessDecision(
                                allowed=False,
                                status_code=429,
                                error_type="daily_total_quota_exceeded",
                                message=f"今日总调用次数已用完（{used_total} / {daily_total_limit}），将于北京时间 {next_reset_bjt_hm(ts)} 自动刷新。",
                                retry_after=sec_left,
                                bucket_id=bucket_id,
                                used=used_total,
                                limit=daily_total_limit,
                                key_row=key_row,
                                policy=policy,
                            )

                    # 3. Per-model-bucket daily limit (PT day)
                    bucket_limits = policy["bucket_limits"]
                    bucket_limit = int(
                        bucket_limits.get(bucket_id, policy["fallback_bucket_limit"])
                    )
                    brow = conn.execute(
                        "SELECT success_count FROM daily_usage WHERE subject_id=? AND pt_date=? AND bucket_id=?",
                        (subject_id, pt_day, bucket_id),
                    ).fetchone()
                    used_bucket = int(brow["success_count"]) if brow else 0
                    inflight_bucket = self._inflight.get((subject_id, pt_day, bucket_id), 0)
                    if bucket_limit != UNLIMITED and (used_bucket + inflight_bucket >= bucket_limit):
                        sec_left = seconds_until_pt_midnight(ts)
                        return AccessDecision(
                            allowed=False,
                            status_code=429,
                            error_type="bucket_quota_exceeded",
                            message=f"模型档位「{bucket_id}」今日配额已用完（{used_bucket} / {bucket_limit}），将于北京时间 {next_reset_bjt_hm(ts)} 自动刷新。",
                            retry_after=sec_left,
                            bucket_id=bucket_id,
                            used=used_bucket,
                            limit=bucket_limit,
                            key_row=key_row,
                            policy=policy,
                        )

                    # Reserve in-flight counters atomically
                    self._inflight[(subject_id, pt_day, bucket_id)] = inflight_bucket + 1
                    self._inflight_total[(subject_id, pt_day)] = (
                        self._inflight_total.get((subject_id, pt_day), 0) + 1
                    )
                    self._inflight_lifetime[key_row["id"]] = (
                        self._inflight_lifetime.get(key_row["id"], 0) + 1
                    )
                finally:
                    conn.close()

        reservation = QuotaReservation(
            subject_id=subject_id,
            pt_date=pt_day,
            bucket_id=bucket_id,
            key_row_id=key_row["id"],
            key_id=key_row["key_id"],
            key_name=key_row["name"],
            discord_id=key_row.get("discord_id"),
            save_payload=policy["save_payload"],
            allow_web_search=bool(key_row.get("allow_web_search", True)),
            allowed_account_tiers=list(policy["allowed_account_tiers"]),
            model=model,
            used_before=used_bucket,
            limit=bucket_limit,
            grant_id=reserved_grant_id,
            client_ua=norm_ua_for_log,
            client_ip=(client_ip or "")[:64],
            ua_flagged=ua_flagged,
        )
        return AccessDecision(
            allowed=True,
            status_code=200,
            bucket_id=bucket_id,
            used=used_bucket,
            limit=bucket_limit,
            ua_flagged=ua_flagged,
            key_row=key_row,
            policy=policy,
            reservation=reservation,
        )

    def _decrement_inflight_locked(self, res: QuotaReservation) -> None:
        k1 = (res.subject_id, res.pt_date, res.bucket_id)
        v1 = self._inflight.get(k1, 0) - 1
        if v1 > 0:
            self._inflight[k1] = v1
        else:
            self._inflight.pop(k1, None)

        k2 = (res.subject_id, res.pt_date)
        v2 = self._inflight_total.get(k2, 0) - 1
        if v2 > 0:
            self._inflight_total[k2] = v2
        else:
            self._inflight_total.pop(k2, None)

        v3 = self._inflight_lifetime.get(res.key_row_id, 0) - 1
        if v3 > 0:
            self._inflight_lifetime[res.key_row_id] = v3
        else:
            self._inflight_lifetime.pop(res.key_row_id, None)

        if res.grant_id is not None:
            vg = self._inflight_grants.get(res.grant_id, 0) - 1
            if vg > 0:
                self._inflight_grants[res.grant_id] = vg
            else:
                self._inflight_grants.pop(res.grant_id, None)

    def commit_quota_slot(self, res: QuotaReservation | None) -> None:
        """Commit 1 successful call to SQLite and release the in-flight reservation."""
        if res is None:
            return
        now = time.time()
        with self._lock:
            if res.committed or res.released:
                return
            conn = None
            try:
                conn = self._connect()
                for bid in (res.bucket_id, "__total__"):
                    conn.execute(
                        """
                        INSERT INTO daily_usage (subject_id, pt_date, bucket_id, success_count, error_count, updated_at)
                        VALUES (?, ?, ?, 1, 0, ?)
                        ON CONFLICT(subject_id, pt_date, bucket_id)
                        DO UPDATE SET success_count = success_count + 1, updated_at = excluded.updated_at
                        """,
                        (res.subject_id, res.pt_date, bid, now),
                    )
                    self.peer.bump(conn, "daily_usage", f"{res.subject_id}|{res.pt_date}|{bid}", now)
                conn.execute(
                    "UPDATE api_keys SET total_used=total_used+1, updated_at=COALESCE(?,updated_at) WHERE id=?",
                    (None if self.peer.enabled else now, res.key_row_id),
                )
                if self.peer.enabled:
                    key = conn.execute("SELECT key_id FROM api_keys WHERE id=?", (res.key_row_id,)).fetchone()
                    if key:
                        self.peer.bump(conn, "api_key_used", key[0], now)
                if res.grant_id is not None:
                    updated = conn.execute(
                        """
                        UPDATE quota_grants
                        SET used_valid = used_valid + 1,
                            status = CASE
                                WHEN status = 'active' AND (used_valid + 1) >= (granted_quota - returned_quota)
                                THEN 'exhausted'
                                ELSE status
                            END,
                            updated_at = ?
                        WHERE id = ? AND (? OR used_valid < granted_quota - returned_quota)
                        """,
                        # A peer may have charged a call since this successful request was reserved.
                        (now, res.grant_id, self.peer.enabled),
                    )
                    if updated.rowcount != 1:
                        raise RuntimeError("Grant no longer has available quota")
                    self.peer.bump(conn, "quota_grant", res.grant_id, now)
                conn.commit()
                res.committed = True
            finally:
                res.released = not res.committed
                self._decrement_inflight_locked(res)
                if conn is not None:
                    conn.close()

    def release_quota_slot(self, res: QuotaReservation | None, *, record_error: bool = False) -> None:
        """Release an in-flight reservation without deducting quota (used on failure/cancel)."""
        if res is None:
            return
        now = time.time()
        with self._lock:
            if res.committed or res.released:
                return
            res.released = True
            self._decrement_inflight_locked(res)
            if record_error:
                conn = self._connect()
                try:
                    conn.execute(
                        """
                        INSERT INTO daily_usage (subject_id, pt_date, bucket_id, success_count, error_count, updated_at)
                        VALUES (?, ?, ?, 0, 1, ?)
                        ON CONFLICT(subject_id, pt_date, bucket_id)
                        DO UPDATE SET error_count = error_count + 1, updated_at = excluded.updated_at
                        """,
                        (res.subject_id, res.pt_date, res.bucket_id, now),
                    )
                    self.peer.bump(conn, "daily_usage", f"{res.subject_id}|{res.pt_date}|{res.bucket_id}", now, a=0, b=1)
                    conn.commit()
                finally:
                    conn.close()

    # ------------------------------------------------------------------ Quota Snapshot (for Portal /my & Admin)

    def get_quota_snapshot_for_key(self, key_row: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        pt_day = pt_date_key(ts)
        policy = self.resolve_effective_policy(key_row)
        subject_id = policy["subject_id"]
        is_discord_lottery = (
            key_row.get("owner_type") == "discord"
            and bool(key_row.get("discord_id"))
            and self.is_lottery_mode_enabled()
        )
        active_grant_row = None
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT bucket_id, success_count, error_count FROM daily_usage WHERE subject_id=? AND pt_date=?",
                    (subject_id, pt_day),
                ).fetchall()
                used_map = {str(r["bucket_id"]): int(r["success_count"]) for r in rows}
                if is_discord_lottery:
                    active_grant_row = conn.execute(
                        "SELECT * FROM quota_grants WHERE discord_id=? AND pt_date=? AND status='active' ORDER BY id DESC LIMIT 1",
                        (str(key_row["discord_id"]), pt_day),
                    ).fetchone()
            finally:
                conn.close()

        bucket_items = []
        for b in policy["buckets"]:
            if not b.get("enabled", True):
                continue
            bid = b["id"]
            if is_discord_lottery:
                if active_grant_row is not None and str(active_grant_row["bucket_id"]) == bid:
                    lim = max(0, int(active_grant_row["granted_quota"]) - int(active_grant_row["returned_quota"]))
                    used = int(active_grant_row["used_valid"])
                else:
                    lim = 0
                    used = used_map.get(bid, 0)
            else:
                lim = int(policy["bucket_limits"].get(bid, policy["fallback_bucket_limit"]))
                used = used_map.get(bid, 0)
            bucket_items.append(
                {
                    "id": bid,
                    "display_name": b["display_name"],
                    "limit": lim,
                    "used": used,
                    "remaining": UNLIMITED if lim == UNLIMITED else max(0, lim - used),
                    "claimed": bool(active_grant_row is not None and str(active_grant_row["bucket_id"]) == bid) if is_discord_lottery else True,
                }
            )
        total_used_today = used_map.get("__total__", sum(x["used"] for x in bucket_items))
        total_limit_today = int(policy["daily_total_limit"])
        return {
            "pt_date": pt_day,
            "next_reset_ts": next_pt_midnight_ts(ts),
            "seconds_until_reset": seconds_until_pt_midnight(ts),
            "tier_id": policy["tier_id"],
            "tier_name": policy["tier_name"],
            "rpm_limit": policy["rpm_limit"],
            "daily_total_limit": total_limit_today,
            "daily_total_used": total_used_today,
            "daily_total_remaining": (
                UNLIMITED
                if total_limit_today == UNLIMITED
                else max(0, total_limit_today - total_used_today)
            ),
            "buckets": bucket_items,
            "lifetime_total_limit": int(key_row.get("total_limit", UNLIMITED)),
            "lifetime_total_used": int(key_row.get("total_used", 0)),
            "expires_at": key_row.get("expires_at"),
            "status": self._compute_key_status_label(key_row, now=ts),
            "save_payload": policy["save_payload"],
        }

    # ------------------------------------------------------------------ Privacy-Isolated Request Logs

    def record_log(
        self,
        *,
        key_id: str,
        key_name: str,
        model: str,
        status_code: int,
        duration_ms: float,
        discord_id: str | None = None,
        protocol: str = "openai",
        bucket_id: str | None = None,
        upstream_account: str = "",
        is_stream: bool = False,
        is_cache: bool = False,
        usage: dict[str, Any] | None = None,
        error_type: str = "",
        error_message: str = "",
        save_payload: bool = False,
        request_payload: str | None = None,
        response_payload: str | None = None,
        client_ua: str = "",
        client_ip: str = "",
        ua_flagged: bool = False,
        now: float | None = None,
    ) -> int:
        ts = time.time() if now is None else float(now)
        pt_day = pt_date_key(ts)
        bid = bucket_id or resolve_bucket(model, self.list_buckets())
        pt_tok = int((usage or {}).get("prompt_tokens") or 0)
        ct_tok = int((usage or {}).get("completion_tokens") or 0)
        tt_tok = int((usage or {}).get("total_tokens") or (pt_tok + ct_tok))
        # Strict privacy isolation: NEVER store payload unless save_payload is explicitly True
        req_body = (request_payload[:32768] if request_payload else None) if save_payload else None
        resp_body = (response_payload[:65536] if response_payload else None) if save_payload else None
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO request_logs
                    (ts, pt_date, key_id, key_name, discord_id, protocol, model, bucket_id,
                     upstream_account, status_code, duration_ms, is_stream, is_cache,
                     prompt_tokens, completion_tokens, total_tokens, error_type, error_message,
                     request_payload, response_payload, client_ua, client_ip, ua_flagged)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        pt_day,
                        key_id,
                        key_name,
                        discord_id,
                        protocol,
                        model,
                        bid,
                        upstream_account,
                        int(status_code),
                        round(float(duration_ms), 1),
                        1 if is_stream else 0,
                        1 if is_cache else 0,
                        pt_tok,
                        ct_tok,
                        tt_tok,
                        error_type[:80],
                        error_message[:500],
                        req_body,
                        resp_body,
                        (client_ua or "")[:280],
                        (client_ip or "")[:64],
                        1 if ua_flagged else 0,
                    ),
                )
                # Keep log table bounded (retain latest 50,000 rows)
                conn.execute(
                    """
                    DELETE FROM request_logs
                    WHERE id <= (SELECT id FROM request_logs ORDER BY id DESC LIMIT 1 OFFSET 50000)
                    """
                )
                conn.commit()
                return int(cur.lastrowid or 0)
            finally:
                conn.close()

    def get_portal_user_records(
        self, discord_id: str, *, range_mode: str = "current_cycle", status_filter: str = "all",
        protocol: str = "", model: str = "", search: str = "", limit: int = 80, now: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        did = str(discord_id or "").strip()
        if not did or range_mode not in ("current_cycle", "previous_cycle", "last_24h", "all"):
            raise ValueError("无效的用户或查询范围")
        if status_filter not in ("all", "success", "failure") or protocol not in ("", "openai", "gemini"):
            raise ValueError("无效的状态或协议")
        limit = max(1, min(int(limit), 300))
        clauses = ["discord_id=?"]
        args: list[Any] = [did]
        if range_mode in ("current_cycle", "previous_cycle"):
            day = date.fromisoformat(pt_date_key(ts))
            if range_mode == "previous_cycle":
                day -= timedelta(days=1)
            clauses.append("pt_date=?")
            args.append(day.isoformat())
        elif range_mode == "last_24h":
            clauses.append("ts>=?")
            args.append(ts - 86400)
        if protocol:
            clauses.append("protocol=?")
            args.append(protocol)
        if model:
            clauses.append("(model=? OR bucket_id=?)")
            args.extend([model, model])
        if search.strip():
            fields = ("model", "bucket_id", "protocol", "error_type", "error_message", "CAST(status_code AS TEXT)")
            clauses.append("(" + " OR ".join(f"{field} LIKE ?" for field in fields) + ")")
            args.extend([f"%{search.strip()}%"] * len(fields))
        where = " AND ".join(clauses)
        success = "(status_code>=200 AND status_code<400)"
        failure = "(status_code>=400 OR status_code<=0)"
        filtered = where + {"all": "", "success": " AND " + success, "failure": " AND " + failure}[status_filter]
        valid = "(completion_tokens>0 AND duration_ms>0)"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN")
                counts = dict(conn.execute(
                    f"""SELECT COUNT(*) AS "all", COUNT(*) FILTER (WHERE {success}) AS success,
                        COUNT(*) FILTER (WHERE {failure}) AS failure FROM request_logs WHERE {where}""", args,
                ).fetchone())
                models = [dict(row) for row in conn.execute(
                    f"""SELECT model, COUNT(*) AS count FROM request_logs WHERE {where}
                        GROUP BY model ORDER BY count DESC, model""", args,
                )]
                stats = dict(conn.execute(
                    f"""SELECT COUNT(*) AS total_calls, COUNT(*) FILTER (WHERE {success}) AS success_calls,
                        COUNT(*) FILTER (WHERE {failure}) AS failure_calls,
                        COALESCE(ROUND(AVG(duration_ms), 2),0) AS avg_duration_ms,
                        COALESCE(ROUND(1000.0 * TOTAL(completion_tokens) FILTER (WHERE {valid})
                            / TOTAL(duration_ms) FILTER (WHERE {valid}), 2),0) AS avg_tps,
                        COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
                        COALESCE(SUM(completion_tokens),0) AS completion_tokens,
                        COALESCE(SUM(total_tokens),0) AS total_tokens, COALESCE(SUM(is_cache),0) AS cache_hits
                        FROM request_logs WHERE {filtered}""", args,
                ).fetchone())
                stats["success_rate_pct"] = round(100 * stats["success_calls"] / max(1, stats["total_calls"]), 2)
                records = [dict(row) for row in conn.execute(
                    f"""SELECT id, ts, pt_date, protocol, model, bucket_id, status_code, {success} AS ok,
                        duration_ms, CASE WHEN {valid} THEN ROUND(1000.0*completion_tokens/duration_ms,2)
                        ELSE 0 END AS tps, is_stream, is_cache, prompt_tokens, completion_tokens,
                        total_tokens, error_type, error_message FROM request_logs WHERE {filtered}
                        ORDER BY ts DESC, id DESC LIMIT ?""", [*args, limit],
                )]
                for row in records:
                    for flag in ("ok", "is_stream", "is_cache"):
                        row[flag] = bool(row[flag])
                history = [dict(row) for row in conn.execute(
                    """SELECT a.id, a.updated_at AS ts, a.pt_date, a.window_idx, a.bucket_id,
                           a.requested_quota, a.granted_quota, a.status, a.note, a.created_at, a.updated_at,
                           COALESCE(g.used_valid,0) AS used_valid, COALESCE(g.returned_quota,0) AS returned_quota,
                           g.status AS grant_status
                       FROM lottery_applications a LEFT JOIN quota_grants g
                         ON g.discord_id=a.discord_id AND g.pt_date=a.pt_date AND g.window_idx=a.window_idx
                         AND g.bucket_id=a.bucket_id AND g.window_idx<>0
                       WHERE a.discord_id=?
                       UNION ALL
                       SELECT id, created_at, pt_date, window_idx, bucket_id, granted_quota, granted_quota,
                           'direct', '管理员直发', created_at, updated_at, used_valid, returned_quota, status
                       FROM quota_grants WHERE discord_id=? AND window_idx=0
                       ORDER BY ts DESC, id DESC LIMIT 60""", (did, did),
                )]
            finally:
                conn.close()
        return {
            "ok": True,
            "pt_date": pt_date_key(ts),
            "range": range_mode,
            "counts": counts,
            "models": models,
            "stats": stats,
            "records": records,
            "lottery_history": history,
        }

    def query_logs(
        self,
        *,
        key_id: str | None = None,
        discord_id: str | None = None,
        model: str | None = None,
        search: str | None = None,
        limit: int = 100,
        include_payload: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if key_id:
            clauses.append("key_id = ?")
            params.append(key_id)
        if discord_id:
            clauses.append("discord_id = ?")
            params.append(discord_id)
        if model:
            clauses.append("model = ?")
            params.append(model)
        if search:
            q = f"%{search.strip()}%"
            clauses.append("(key_name LIKE ? OR model LIKE ? OR error_message LIKE ? OR upstream_account LIKE ? OR client_ua LIKE ?)")
            params.extend([q, q, q, q, q])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 500))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"SELECT * FROM request_logs {where} ORDER BY ts DESC LIMIT ?",
                    (*params, lim),
                ).fetchall()
                out = []
                for r in rows:
                    item = {
                        "id": int(r["id"]),
                        "ts": float(r["ts"]),
                        "pt_date": r["pt_date"],
                        "key_id": r["key_id"],
                        "key_name": r["key_name"],
                        "discord_id": r["discord_id"],
                        "protocol": r["protocol"],
                        "model": r["model"],
                        "bucket_id": r["bucket_id"],
                        "upstream_account": r["upstream_account"],
                        "status_code": int(r["status_code"]),
                        "duration_ms": float(r["duration_ms"]),
                        "is_stream": bool(r["is_stream"]),
                        "is_cache": bool(r["is_cache"]),
                        "prompt_tokens": int(r["prompt_tokens"]),
                        "completion_tokens": int(r["completion_tokens"]),
                        "total_tokens": int(r["total_tokens"]),
                        "error_type": r["error_type"],
                        "error_message": r["error_message"],
                        "client_ua": str(r["client_ua"] or ""),
                        "client_ip": str(r["client_ip"] or ""),
                        "ua_flagged": bool(r["ua_flagged"]),
                        "has_payload": bool(r["request_payload"] or r["response_payload"]),
                    }
                    if include_payload:
                        item["request_payload"] = r["request_payload"]
                        item["response_payload"] = r["response_payload"]
                    out.append(item)
                return out
            finally:
                conn.close()

    def get_dashboard_summary(self, *, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        pt_day = pt_date_key(ts)
        with self._lock:
            conn = self._connect()
            try:
                total_users = conn.execute("SELECT COUNT(*) FROM discord_users").fetchone()[0]
                banned_users = conn.execute(
                    "SELECT COUNT(*) FROM discord_users WHERE is_banned=1"
                ).fetchone()[0]
                revoked_users = conn.execute(
                    "SELECT COUNT(*) FROM discord_users WHERE guild_status='revoked'"
                ).fetchone()[0]
                flagged_ua_users = conn.execute(
                    "SELECT COUNT(*) FROM discord_users WHERE ua_flag_count > 0 AND is_banned = 0"
                ).fetchone()[0]
                frozen_users = conn.execute(
                    "SELECT COUNT(*) FROM discord_users WHERE (application_frozen = 1 OR penalty_stacks >= ?) AND is_banned = 0",
                    (FREEZE_PENALTY_STACKS,),
                ).fetchone()[0]
                pending_appeals = conn.execute(
                    "SELECT COUNT(*) FROM penalty_appeals WHERE status = 'pending'"
                ).fetchone()[0]
                total_keys = conn.execute("SELECT COUNT(*) FROM api_keys").fetchone()[0]
                active_keys = conn.execute(
                    "SELECT COUNT(*) FROM api_keys WHERE enabled=1"
                ).fetchone()[0]
                today_rows = conn.execute(
                    "SELECT bucket_id, SUM(success_count) AS s, SUM(error_count) AS e FROM daily_usage WHERE pt_date=? GROUP BY bucket_id",
                    (pt_day,),
                ).fetchall()
                by_bucket = {
                    str(r["bucket_id"]): {"success": int(r["s"] or 0), "error": int(r["e"] or 0)}
                    for r in today_rows
                    if str(r["bucket_id"]) != "__total__"
                }
                today_total = sum(v["success"] for v in by_bucket.values())
                today_errors = sum(v["error"] for v in by_bucket.values())
                return {
                    **quota_clock(ts),
                    "discord_users_total": int(total_users),
                    "discord_users_banned": int(banned_users),
                    "discord_users_revoked": int(revoked_users),
                    "discord_users_ua_flagged": int(flagged_ua_users),
                    "discord_users_frozen": int(frozen_users),
                    "pending_appeals": int(pending_appeals),
                    "keys_total": int(total_keys),
                    "keys_active": int(active_keys),
                    "today_success": int(today_total),
                    "today_errors": int(today_errors),
                    "today_by_bucket": by_bucket,
                }
            finally:
                conn.close()

    # ------------------------------------------------------------------ Hot Backup for Painless VPS Migration

    def hot_backup(self, dest_file: str | Path) -> Path:
        """Perform an online consistent SQLite backup safe under active traffic."""
        dst = Path(dest_file)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src_conn = self._connect()
            dst_conn = sqlite3.connect(str(dst))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
        return dst


_GLOBAL_STORE: ZyStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> ZyStore:
    global _GLOBAL_STORE
    with _STORE_LOCK:
        if _GLOBAL_STORE is None:
            _GLOBAL_STORE = ZyStore()
        return _GLOBAL_STORE


def reset_store_for_test(db_path: str | Path) -> ZyStore:
    global _GLOBAL_STORE
    with _STORE_LOCK:
        _GLOBAL_STORE = ZyStore(db_path)
        return _GLOBAL_STORE
