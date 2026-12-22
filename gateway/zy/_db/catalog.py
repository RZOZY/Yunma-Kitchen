from __future__ import annotations

import sqlite3
from typing import Any

from .. import db


class CatalogMixin:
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
                        "match_patterns": db._json_loads(r["match_patterns_json"], []),
                        "default_daily_limit": int(r["default_daily_limit"]),
                        "min_claim": int(r["min_claim"]),
                        "max_claim": int(r["max_claim"]),
                        "daily_pool_override": int(r["daily_pool_override"]),
                        "enabled": bool(r["enabled"]),
                        "sort_order": int(r["sort_order"]),
                        "updated_at": float(r["updated_at"]),
                    }
                    for r in rows if not db.is_retired_ai_studio_model(r["id"])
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
        bid = db.canonicalize_bucket_id(bucket_id)
        if not bid:
            raise ValueError("bucket_id cannot be empty")
        if db.is_retired_ai_studio_model(bid):
            raise ValueError(db.MODEL_RETIRED_MESSAGE)
        now = db.time.time()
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
                base_norm = db.normalize_base_model(bid)
                default_pats = sorted({p for p in (bid.lower(), base_norm) if p})
                patterns = (
                    [str(p).strip() for p in match_patterns if str(p).strip()]
                    if match_patterns is not None
                    else (db._json_loads(existing["match_patterns_json"], []) if existing else default_pats)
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
                    (bid, d_name, db._json_dumps(patterns), limit_val, min_c, max_c, pool_ov, en_val, order_val, now),
                )
                # Keep default tier synced when its bucket limit wasn't explicitly removed
                trow = conn.execute(
                    "SELECT bucket_limits_json FROM quota_tiers WHERE id = 'default'"
                ).fetchone()
                if trow is not None and default_daily_limit is not None:
                    bmap = db._json_loads(trow["bucket_limits_json"], {})
                    bmap[bid] = limit_val
                    conn.execute(
                        "UPDATE quota_tiers SET bucket_limits_json=?, updated_at=? WHERE id='default'",
                        (db._json_dumps(bmap), now),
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
            "bucket_limits": db._json_loads(r["bucket_limits_json"], {}),
            "fallback_bucket_limit": int(r["fallback_bucket_limit"]),
            "rpm_limit": int(r["rpm_limit"]),
            "allowed_models": db._json_loads(r["allowed_models_json"], []),
            "allowed_account_tiers": db._json_loads(r["allowed_account_tiers_json"], []),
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
        now = db.time.time()
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM quota_tiers WHERE id = ?", (tid,)
                ).fetchone()
                cur = self._row_to_tier(existing) if existing else {
                    "name": tid,
                    "description": "",
                    "daily_total_limit": db.UNLIMITED,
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
                        db._json_dumps(cur["bucket_limits"]),
                        int(cur["fallback_bucket_limit"]),
                        int(cur["rpm_limit"]),
                        db._json_dumps(cur["allowed_models"]),
                        db._json_dumps(cur["allowed_account_tiers"]),
                        cur["discord_role_id"] or None,
                        int(cur["priority"]),
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_tier(tid)
