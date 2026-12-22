from __future__ import annotations

import sqlite3
from typing import Any

from .. import db


class LotteryMixin:
    # ------------------------------------------------------------------ 4-Window Weighted Lottery, Rollover, Waste Audit & Appeals

    def is_lottery_mode_enabled(self) -> bool:
        return self.get_setting("lottery_mode_enabled", "1").strip() != "0"

    def get_lottery_config(self) -> dict[str, Any]:
        def _f(key: str, default: float, lo: float, hi: float) -> float:
            try:
                value = float(self.get_setting(key, str(default)) or default)
                return max(lo, min(hi, value)) if db.math.isfinite(value) else default
            except ValueError:
                return default

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(float(self.get_setting(key, str(default)) or default))))
            except (ValueError, OverflowError):
                return default

        return {
            "enabled": self.is_lottery_mode_enabled(),
            "window_times_bjt": self.get_setting("lottery_window_times_bjt", db.DEFAULT_WINDOW_TIMES_BJT) or db.DEFAULT_WINDOW_TIMES_BJT,
            "window_minutes": _i("lottery_window_minutes", db.DEFAULT_WINDOW_MINUTES, 1, 360),
            "pool_safety_ratio": _f("lottery_pool_safety_ratio", db.DEFAULT_POOL_SAFETY_RATIO, 0.1, 1.0),
            "weight_alpha": _f("lottery_weight_alpha", db.DEFAULT_WEIGHT_ALPHA, 0.2, 4.0),
            "pity_multiplier": _f("lottery_pity_multiplier", db.DEFAULT_PITY_MULTIPLIER, 1.0, 3.0),
            "penalty_factor": _f("lottery_penalty_factor", db.DEFAULT_PENALTY_FACTOR, 0.05, 1.0),
            "freeze_stacks": db.FREEZE_PENALTY_STACKS,
            "waste_threshold_pct": int(db.WASTE_THRESHOLD_RATIO * 100),
        }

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
                      and (total == db.UNLIMITED or spent < total))
            allowed = (db._json_loads(key["allowed_models_json"], []) or []) if active else []
            allowed_ids = {db.canonicalize_bucket_id(str(m)) for m in allowed}
            overrides = (db._json_loads(key["bucket_limits_override_json"], {}) or {}) if active else {}
            limits = {db.canonicalize_bucket_id(str(k)): int(v) for k, v in overrides.items()}
            for b in buckets:
                bid = b["id"]
                # Standalone stores use the numeric row ID, peers use the stable key ID.
                used = usage.get((f"key:{key['key_id']}", bid), 0)
                if not self.peer.enabled:
                    used += usage.get((f"key:{key['id']}", bid), 0)
                reserve = limits.get(bid, 0)
                if reserve > 0 and allowed and bid not in allowed_ids:
                    if not any(db.resolve_bucket(m, [b]) == bid or db.fnmatchcase(bid, m)
                               or any(db.fnmatchcase(pattern, m) for pattern in b.get("match_patterns", []))
                               for m in allowed):
                        reserve = 0
                if total != db.UNLIMITED:
                    reserve = min(reserve, max(0, total - spent) + used)
                deductions[bid] += max(used, reserve)
        return deductions

    def resolve_bucket_daily_pool(
        self, bucket: dict[str, Any], *, caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None, manual_deductions: dict[str, int] | None = None,
    ) -> int:
        if manual_deductions is None:
            ts = db.time.time()
            with db.closing(self._connect()) as conn:
                manual_deductions = self._compute_manual_key_deductions_locked(
                    conn, pt_day=db.pt_date_key(ts), buckets=[bucket], ts=ts)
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
        return int(db.DEFAULT_FALLBACK_DAILY_POOLS.get(bid, 160))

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
        frozen = 1 if (new_stacks >= db.FREEZE_PENALTY_STACKS or (int(urow["application_frozen"] or 0) and delta_stacks >= 0 and new_stacks >= db.FREEZE_PENALTY_STACKS)) else 0
        freeze_reason = str(urow["freeze_reason"] or "")
        if new_stacks >= db.FREEZE_PENALTY_STACKS:
            frozen = 1
            freeze_reason = f"累计违规惩罚达 {new_stacks} 层（{snapshot[:80]}），申请窗口已关闭，请通过门户申诉。"
        elif delta_stacks < 0 and new_stacks < db.FREEZE_PENALTY_STACKS:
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
            (db.uuid.uuid4().hex, discord_id, pt_date, reason_code, int(delta_stacks), new_stacks, snapshot[:500], ts),
        )
        return new_stacks

    def _ensure_day_windows_locked(
        self,
        conn: sqlite3.Connection,
        pt_day: str,
        cfg: dict[str, Any],
        ts: float,
    ) -> list[sqlite3.Row]:
        _, _, _, scheduled_slots = db.build_daily_schedule(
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
                seed = db.secrets.token_hex(32)
                shash = db.hashlib.sha256(seed.encode("utf-8")).hexdigest()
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
            elif (q_eff - used_v) * 100 > q_eff * round(db.WASTE_THRESHOLD_RATIO * 100):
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
                    if urow and 0 < int(urow["penalty_stacks"] or 0) < db.FREEZE_PENALTY_STACKS and not int(urow["application_frozen"] or 0):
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
            conn, pt_day=pt_day, buckets=buckets, ts=db.time.time() if ts is None else ts)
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
                or int(urow["penalty_stacks"] or 0) >= db.FREEZE_PENALTY_STACKS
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
            w_val = db.compute_applicant_weight(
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
            drawn, rem_pool = db.run_weighted_bucket_draw(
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
                    rng = db.random.Random(db.hmac.new(
                        seed.encode("utf-8"), f"easter_egg:{kind}:{w_day}:{w_idx}:{bid}".encode("utf-8"),
                        db.hashlib.sha256,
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
            (ts, db._json_dumps(summary), w_day, w_idx),
        )
        return summary

    def tick_lottery_and_audits(self, *, now: float | None = None, peer_ready: bool = False) -> dict[str, Any]:
        """Idempotently audit yesterday's expired grants and settle any closed lottery windows."""
        ts = db.time.time() if now is None else float(now)
        pt_today = db.pt_date_key(ts)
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
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = db.pt_date_key(ts)
        dur = max(1, min(int(duration_minutes), 240)) * 60.0
        end_ts = min(ts + dur, db.next_pt_midnight_ts(ts))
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
                seed = db.secrets.token_hex(32)
                shash = db.hashlib.sha256(seed.encode("utf-8")).hexdigest()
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
        ts = db.time.time() if now is None else float(now)
        day = db.pt_date_key(ts)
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
        ts = db.time.time() if now is None else float(now)
        pt_today = db.pt_date_key(ts)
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
        ts = db.time.time() if now is None else float(now)
        pt_today = db.pt_date_key(ts)
        did = str(discord_id).strip()
        bid = db.canonicalize_bucket_id(bucket_id)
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
            (db.uuid.uuid4().hex, day, idx, did, kind, bucket, previous if kind == "switch" else "",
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
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        if not self.is_lottery_mode_enabled():
            raise ValueError("当前站点未开启分时抽签模式。")
        if self.is_maintenance_closed():
            raise ValueError(self.get_maintenance_message())

        did = str(discord_id).strip()
        bid = db.canonicalize_bucket_id(bucket_id)
        q_req = int(requested_quota)
        pt_today = db.pt_date_key(ts)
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

                w_preview = db.compute_applicant_weight(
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
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        pt_today = db.pt_date_key(ts)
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
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        did = str(discord_id).strip()
        pt_today = db.pt_date_key(ts)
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
        ts = db.time.time() if now is None else float(now)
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
                frozen = bool(urow["application_frozen"] or stacks >= db.FREEZE_PENALTY_STACKS)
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
                    (db.uuid.uuid4().hex, did, stacks, 1 if frozen else 0, reason, db._json_dumps(snap), ts),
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
                        "current_frozen": bool(r["current_frozen"] or int(r["current_stacks"] or 0) >= db.FREEZE_PENALTY_STACKS),
                        "user_reason": r["user_reason"],
                        "events_snapshot": db._json_loads(r["events_snapshot_json"], []),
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
        ts = db.time.time() if now is None else float(now)
        pt_today = db.pt_date_key(ts)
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
                            (db.uuid.uuid4().hex, did, pt_today, -cur_stacks, f"申诉通过：已清零全部惩罚并恢复申请资格。{reply}", ts),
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
        ts = db.time.time() if now is None else float(now)
        self.tick_lottery_and_audits(now=ts)
        pt_today = db.pt_date_key(ts)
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
                        "summary": db._json_loads(r["summary_json"], {}),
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
            **db.quota_clock(ts),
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
        from ..discord_auth import build_discord_avatar_url
        with db.closing(self._connect()) as conn:
            row = conn.execute("SELECT discord_id FROM discord_users WHERE avatar=? LIMIT 1", (avatar,)).fetchone()
        return build_discord_avatar_url(row[0], avatar) if row else ""

    def get_lottery_arena(self, viewer_did: str, *, sim_bucket: str = "", sim_quota: int = 0,
                          now: float | None = None) -> dict[str, Any]:
        from ..discord_auth import build_discord_avatar_url

        ts = db.time.time() if now is None else now
        viewer = str(viewer_did)
        state = self.get_portal_lottery_state(viewer, now=ts)
        day, opened = state["pt_date"], state["current_open_window"]
        idx = opened["window_idx"] if opened else -1
        cfg = state["config"]
        me = state["my_status"] or {}
        names = {p["id"]: p["display_name"] for p in state["pools"]}
        # Take one read snapshot. No DB lock is held during the simulations.
        with db.closing(self._connect()) as conn:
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
            return db.compute_applicant_weight(
                requested_quota=quota, min_claim=minimum, alpha=cfg["weight_alpha"],
                loss_streak=losses(did), pity_multiplier=cfg["pity_multiplier"],
                penalty_stacks=users[did]["penalty_stacks"], penalty_factor=cfg["penalty_factor"])

        stats = {}
        for did, won, lost, wins, losses_tail in history:
            rate = round(100 * won / (won + lost), 1)
            stats[did] = dict(won_count=won, lost_count=lost, total_settled=won+lost,
                              win_streak=wins, loss_streak=losses_tail, win_rate_pct=rate,
                              title_badge=db.title_badge(won, lost, wins, losses_tail, rate))

        def public(did):
            u = users.get(did)
            display = (u["global_name"] or u["username"]) if u else ""
            avatar = u["avatar"] if u else ""
            # Custom CDN paths embed the Discord ID. Only the image hash leaves the server.
            url = (f"/api/portal/lottery/arena/avatar/{avatar}" if db.re.fullmatch(r"(?:a_)?[0-9a-f]{32}", avatar or "")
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
                    and not u["application_frozen"] and u["penalty_stacks"] < db.FREEZE_PENALTY_STACKS):
                by_bucket.setdefault(row["bucket_id"], []).append(dict(row))
        simulation = None
        pools = []
        for pool in state["pools"]:
            bid, minimum = pool["id"], pool["min_claim"]
            avail, maximum = pool["window_pool_available"], pool["effective_max_claim"]
            apps = by_bucket.get(bid, [])
            for app in apps:
                app["weight"] = weight(app["discord_id"], app["requested_quota"], minimum)
            odds = db.estimate_bucket_win_probabilities(avail, apps)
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
                return db.simulate_single_candidate_prob(avail, apps, viewer_did=viewer,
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
            summary = db._json_loads(latest["summary_json"], {})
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
                chances[bid] = db.estimate_bucket_win_probabilities(int(available), draw)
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
            item["time_bjt"] = db.bjt_now(row["created_at"]).strftime("%H:%M:%S")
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
        return dict(ok=True, **db.quota_clock(ts), window_open=bool(opened), open_window=opened,
                    seconds_until_close=rem_sec, alpha=cfg["weight_alpha"],
                    next_window=state["next_window"], config={k: cfg[k] for k in
                    ("weight_alpha", "pity_multiplier", "penalty_factor")}, my_state=mine,
                    simulation=simulation, sim=simulation,
                    sim_win_prob_pct=(simulation["win_prob_pct"] if simulation else None),
                    pools=pools, live_feed=live_feed, latest_settlement=bulletin,
                    leaderboards={"lucky": board(True), "unlucky": board(False)})

    def get_admin_lottery_activity(self, *, now: float | None = None) -> dict[str, Any]:
        """Return today's lottery state plus recent applications and active grants for Admin inspection."""
        ts = db.time.time() if now is None else float(now)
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
