"""Standing notices, release previews and lottery activity views."""
from __future__ import annotations

from typing import Any

from ..token_estimator import GOVERNED, THRESHOLDS, pool_prefix


_PUBLIC_MODEL_FIELDS = (
    "health", "bottleneck_axis", "cooling_accounts", "available_accounts", "eligible_accounts",
    "req_remaining_pct", "token_remaining_pct", "pool_remaining_pct", "block_reason",
    "sampled_at", "next_reset_bjt_label",
)


def _public_model(bucket, capacity, available):
    prefix = pool_prefix(bucket["id"])
    return dict(id=bucket["id"], display_name=bucket["display_name"], window_pool=available,
                ticket_tokens=THRESHOLDS[prefix + "_ticket_tokens"],
                max_input_tokens=THRESHOLDS[prefix + "_hard_max"],
                **{key: capacity[key] for key in _PUBLIC_MODEL_FIELDS})


class LotteryViewsMixin:
    def standing_notice(self, did):
        from . import lottery as _lottery

        ts = _lottery.db.time.time()
        with self._lock, _lottery.db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
            if not row:
                return {}
            grant = conn.execute(f"SELECT junk_strikes FROM quota_grants WHERE discord_id=? AND {self._ACTIVE_GRANT}",
                                 (did, _lottery.db.pt_date_key(ts), ts)).fetchone()
            events = [dict(event_uid="pe_" + str(e["uid"] or e["id"]), created_at=int(e["created_at"]),
                           kind=e["reason_code"], delta_stacks=e["delta_stacks"],
                           title=e["snapshot"] or e["reason_code"], detail="连续 72 小时无新违规后，每日自动减免一层。")
                      for e in conn.execute("SELECT * FROM penalty_events WHERE discord_id=? ORDER BY created_at DESC,id DESC LIMIT 8", (did,))]
            return dict(penalty_stacks=row["penalty_stacks"], penalty_cap=4,
                        weight_factor=_lottery.db.DEFAULT_PENALTY_FACTOR ** row["penalty_stacks"],
                        application_frozen=bool(row["application_frozen"]), freeze_source=row["freeze_source"],
                        code_strike_count=row["code_strike_count"], code_strike_limit=3,
                        active_junk_strikes=grant[0] if grant else 0, junk_strike_limit=_lottery.db.JUNK_STRIKE_LIMIT,
                        next_auto_decay_at=_lottery.db.math.ceil(self._next_decay(row)), events=events)

    @staticmethod
    def release_preview(self_or_row, row_or_ts, ts=None, conn=None):
        if ts is not None:
            store = self_or_row
            row = row_or_ts
            cur_ts = float(ts)
        else:
            store = None
            row = self_or_row
            cur_ts = float(row_or_ts)

        has_pending = False
        if conn is not None:
            try:
                cur = conn.execute(
                    "SELECT 1 FROM lottery_windows WHERE status='pending' AND start_ts <= ? AND ? < end_ts LIMIT 1",
                    (cur_ts, cur_ts),
                )
                has_pending = cur.fetchone() is not None
            except Exception:
                has_pending = False
        elif store is not None and hasattr(store, "_connect"):
            try:
                with store._connect() as c:
                    cur = c.execute(
                        "SELECT 1 FROM lottery_windows WHERE status='pending' AND start_ts <= ? AND ? < end_ts LIMIT 1",
                        (cur_ts, cur_ts),
                    )
                    has_pending = cur.fetchone() is not None
            except Exception:
                has_pending = False

        fields = dict(row)
        total = max(0, row["granted_quota"] - row["returned_quota"]
                    - fields.get("reclaimed_quota", 0) - fields.get("orphaned_locked_quota", 0))
        used = row["used_valid"]
        rem = max(0, total - used)
        compensation = fields.get("window_idx", 0) < 0
        deadline = fields.get("expires_at", 0) if compensation else row["created_at"] + 10800
        ok = rem > 0 and (compensation or cur_ts <= deadline or used * 5 >= total or has_pending)
        hint = ("系统退票补偿免除浪费审计。" if compensation else
                f"退回剩余 {rem} 次额度将 100% 免除浪费审计。" if ok else
                f"领票已超过 3 小时，请有效使用至 20%（至少 {(total+4)//5} 次）后再退票。")
        return dict(can_release=ok, is_exempt=ok, used_pct=used*100//max(total, 1),
                    free_deadline_ts=int(deadline), refundable_quota=rem if ok else 0, hint=hint)

    def _grant_view(self, conn, row, ts, names, paused, early):
        gid, gen, bid = row["id"], row["grant_gen"], row["bucket_id"]
        idx = row["window_idx"]
        limit = self.eff_limit(row)
        remaining = max(0, limit - row["used_valid"])
        frozen = self._get_gen_inflight_cost_locked(conn, gid, self.grant_key(row), gen)
        preview = self.release_preview(row, ts, conn=conn)
        if frozen or self.has_grant_inflight(gid, conn=conn):
            preview.update(can_release=False, refundable_quota=0, hint="请等待生成中的请求结束后再退票。")
        return dict(
            id=gid, grant_id=gid, grant_gen=gen, pt_date=row["pt_date"], window_idx=idx,
            bucket_id=bid, bucket_name=names.get(bid, bid), display_name=names.get(bid, bid),
            granted_quota=row["granted_quota"], eff_limit=limit, used_valid=row["used_valid"],
            returned_quota=row["returned_quota"], reclaimed_quota=row["reclaimed_quota"],
            orphaned_locked_quota=row["orphaned_locked_quota"], inflight_reserved=frozen,
            remaining_quota=remaining, remaining=remaining,
            spendable_now=0 if paused else max(0, remaining - frozen),
            status=row["status"], is_paused=paused, expires_at=row["expires_at"],
            source="compensation" if idx < 0 else "manual" if idx == 0 else "lottery",
            can_early_return=preview["can_release"], early_return_deadline_ts=preview["free_deadline_ts"],
            release_preview=preview, early_return_exempt=preview["is_exempt"], can_apply_early=early,
            shortened_exempt=bool(row["shortened_exempt"]), is_manual=idx == 0,
            label_bjt=self._grant_label(idx), easter_egg_quota=row["easter_egg_quota"],
            calls_valid=row["calls_valid"], junk_strikes=row["junk_strikes"],
        )

    def portal_pool_status(self):
        return self._lottery_state(status_only=True)["pools"]

    def get_portal_lottery_state(self, discord_id: str | None = None, *, now: float | None = None) -> dict[str, Any]:
        return self._lottery_state(discord_id, now=now)

    def _lottery_state(self, discord_id=None, *, now=None, admin=False, status_only=False):
        """Read schedule and balances from one snapshot, even before the first scheduler tick."""
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
        bjt_today = _lottery.bjt_date_key(ts)
        cfg = self.get_lottery_config()
        buckets = [b for b in self.list_buckets() if b["enabled"] and b["id"] in GOVERNED]
        b_name_map = {b["id"]: b["display_name"] for b in buckets}

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN")
                midnight = _lottery.db.bjt_now(ts).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                w_rows = conn.execute("""SELECT * FROM lottery_windows WHERE pt_date=?
                    OR (pt_date<? AND (status='awaiting_snapshot' OR end_ts>=?
                        OR (end_ts>=? AND settled_at>=?)))
                    OR (pt_date>? AND status='pending')
                    ORDER BY start_ts, window_idx""", (bjt_today, bjt_today, midnight, midnight-120, midnight, bjt_today)).fetchall()

                windows_out: list[dict[str, Any]] = []
                current_open: dict[str, Any] | None = None
                next_upcoming: dict[str, Any] | None = None

                for r in w_rows:
                    w_idx = int(r["window_idx"])
                    s_ts = float(r["start_ts"])
                    e_ts = float(r["end_ts"])
                    st_db = str(r["status"])
                    if st_db != "pending":
                        live_state = st_db
                    elif ts >= e_ts:
                        live_state = "awaiting_snapshot"
                    elif ts >= s_ts:
                        live_state = "open"
                    else:
                        live_state = "upcoming"
                    summary = _lottery.db._json_loads(r["summary_json"], {})
                    if not admin:
                        summary = {bid: {k: v for k, v in result.items() if k in (
                            "applicants", "winners", "granted_sum", "void_outage")}
                            for bid, result in summary.items() if isinstance(result, dict)}
                    item = {
                        "bjt_date": r["pt_date"],
                        "window_idx": w_idx,
                        "label_bjt": r["label_bjt"],
                        "is_bonus": bool(r["is_bonus"]),
                        "start_ts": s_ts,
                        "end_ts": e_ts,
                        "state": live_state,
                        "settled": st_db == "settled",
                        "seed_hash": r["seed_hash"],
                        "server_seed": r["server_seed"] if st_db == "settled" else None,
                        "summary": summary,
                        "remaining_seconds": max(0, int(e_ts - ts)) if live_state == "open" else 0,
                        "seconds_until_open": max(0, int(s_ts - ts)) if live_state == "upcoming" else 0,
                    }
                    if r["pt_date"] <= bjt_today:
                        windows_out.append(item)
                    # A manually opened window can overlap the automatic schedule.
                    if live_state == "open" and (current_open is None or s_ts > current_open["start_ts"]):
                        current_open = item
                    elif live_state == "upcoming" and next_upcoming is None:
                        next_upcoming = item

                if current_open:
                    current_open["expires_at"] = self._next_regular_end_locked(conn, current_open["end_ts"], optional=True)
                next_regular_end_ts = self._next_regular_end_locked(conn, ts, optional=True)
                target_win = current_open or next_upcoming
                t_idx = target_win["window_idx"] if target_win else 0
                target_day = target_win["bjt_date"] if target_win else bjt_today
                day_settled = target_win is None
                pools_calc = self._compute_window_bucket_pools_locked(
                    conn, draw_ts=target_win["end_ts"] if target_win else ts,
                    buckets=buckets, ts=ts,
                )

                if status_only:
                    return {"pools": [_public_model(b, pools_calc[b["id"]]["capacity"],
                                                   pools_calc[b["id"]]["available"]) for b in buckets]}

                agg_rows = conn.execute(
                    """
                    SELECT bucket_id, COUNT(*) AS cnt, COALESCE(SUM(requested_quota), 0) AS req_sum
                    FROM lottery_applications
                    WHERE pt_date=? AND window_idx=? AND status='pending'
                    GROUP BY bucket_id
                    """,
                    (target_day, t_idx),
                ).fetchall()
                agg_map = {str(r["bucket_id"]): (int(r["cnt"] or 0), int(r["req_sum"] or 0)) for r in agg_rows}

                pools_out = []
                for b in buckets:
                    bid = b["id"]
                    pinfo = pools_calc[bid]
                    avail = pinfo["available"]
                    app_cnt, req_sum = agg_map.get(bid, (0, 0))
                    min_c = int(b["min_claim"])
                    max_c = int(b["max_claim"])
                    if pinfo["capacity"]["block_reason"]:
                        reason = pinfo["capacity"]["block_reason"]
                    elif day_settled:
                        reason = "day_settled"
                    elif avail < min_c:
                        reason = "insufficient_pool"
                    else:
                        reason = "open" if current_open is not None else "upcoming_window"
                    demand_ratio = round(req_sum / float(avail), 2) if avail > 0 else (99.0 if req_sum > 0 else 0.0)
                    pools_out.append(
                        {
                            **_public_model(b, pinfo["capacity"], avail),
                            "min_claim": min_c,
                            "max_claim": max_c,
                            "effective_max_claim": min(max_c, avail) if not day_settled and avail >= min_c else 0,
                            "block_reason": reason,
                            "window_pool_available": avail,
                            "applicants_count": app_cnt,
                            "requested_sum": req_sum,
                            "demand_ratio": demand_ratio,
                            "can_apply": reason == "open",
                        }
                    )

                    if admin:
                        pools_out[-1].update(pinfo["capacity"], rem_pots=pinfo["rem_pots"], available=avail)

                has_later_window_today = bool(target_win and target_day == bjt_today)

                my_status: dict[str, Any] | None = None
                if discord_id:
                    did = str(discord_id).strip()
                    urow = conn.execute("SELECT * FROM discord_users WHERE discord_id=?", (did,)).fetchone()
                    if urow is not None:
                        u = self._row_to_discord_user(urow, now=ts)
                        losses = urow["daily_loss_streak"] if urow["loss_streak_date"] == target_day else 0
                        mult = (cfg["pity_multiplier"] ** losses) * (
                            cfg["penalty_factor"] ** u["penalty_stacks"]
                        )
                        grants = self.active_grants(conn, ts, did, include_paused=True)
                        paused = self.exhausted_buckets(conn, ts)
                        usable = [g for g in grants if g["bucket_id"] not in paused]
                        blocked = any(g["expires_at"] <= 0 or g["expires_at"] > target_win["end_ts"]
                                      for g in usable) if target_win else bool(usable)
                        eligible = (not blocked and not u["application_frozen"] and not u["is_banned"]
                                    and u["guild_status"] == "active" and u["activation_active"]
                                    and u["penalty_stacks"] < _lottery.db.FREEZE_PENALTY_STACKS)
                        for pool in pools_out:
                            pool["can_apply"] = pool["can_apply"] and eligible
                        can_apply = any(pool["can_apply"] for pool in pools_out)
                        can_apply_early = bool(usable and can_apply)
                        active_grants = [self._grant_view(conn, g, ts, b_name_map, g["bucket_id"] in paused,
                                                         can_apply_early) for g in grants]
                        active_grants.sort(key=lambda g: g["is_paused"])
                        paused_grants = [g for g in active_grants if g["is_paused"]]
                        active_grant = next((g for g in active_grants if not g["is_paused"]), None)
                        win = conn.execute("""
                            SELECT g.window_idx, g.bucket_id, g.granted_quota, g.easter_egg_quota,
                                   g.status, g.audit_status, g.expires_at, g.created_at, w.label_bjt, w.settled_at
                            FROM quota_grants g LEFT JOIN lottery_windows w
                              ON w.pt_date=g.pt_date AND w.window_idx=g.window_idx
                            WHERE g.discord_id=? AND ((g.window_idx>0 AND g.pt_date=?) OR (g.window_idx<=0 AND g.pt_date=?)
                                OR (g.status='active' AND g.expires_at>?)
                                OR (g.status IN ('expired_upstream_exhausted','expired_reclaimed') AND g.updated_at>=?))
                              AND g.status IN ('active','exhausted','returned','expired_upstream_exhausted','expired_reclaimed')
                              AND g.audit_status != 'exempt_retired'
                            ORDER BY g.created_at DESC, g.id DESC LIMIT 1
                        """, (did, bjt_today, _lottery.db.pt_date_key(ts), ts,
                              _lottery.db.next_pt_midnight_ts(ts-86400))).fetchone()
                        latest_win_notice = None
                        if win:
                            bid = win["bucket_id"]
                            latest_win_notice = dict(
                                status=win["status"], audit_status=win["audit_status"],
                                window_idx=win["window_idx"],
                                expires_at=float(win["expires_at"] or 0), is_manual=int(win["window_idx"]) == 0,
                                label_bjt=self._grant_label(win["window_idx"], win["label_bjt"]),
                                bucket_id=bid, display_name=b_name_map.get(bid, bid),
                                granted_quota=win["granted_quota"], easter_egg_quota=win["easter_egg_quota"] or 0,
                                settled_at=win["settled_at"] or win["created_at"],
                            )
                        cur_app = None
                        if current_open is not None:
                            arow = conn.execute(
                                """
                                SELECT * FROM lottery_applications
                                WHERE pt_date=? AND window_idx=? AND discord_id=? AND status='pending'
                                LIMIT 1
                                """,
                                (target_day, int(current_open["window_idx"]), did),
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
                            SELECT a.window_idx, a.bucket_id, a.requested_quota, a.granted_quota,
                                   a.final_weight, a.status, a.note, a.updated_at, g.status AS grant_status
                            FROM lottery_applications a
                            LEFT JOIN quota_grants g
                              ON g.pt_date=a.pt_date AND g.window_idx=a.window_idx AND g.discord_id=a.discord_id AND g.bucket_id=a.bucket_id
                            WHERE a.pt_date IN (?, ?) AND a.discord_id=? AND a.status != 'pending'
                            ORDER BY a.window_idx DESC, a.id DESC
                            """,
                            (bjt_today, target_day, did),
                        ).fetchall()
                        pen_rows = conn.execute(
                            "SELECT reason_code, delta_stacks, stacks_after, snapshot, created_at FROM penalty_events WHERE discord_id=? ORDER BY id DESC LIMIT 6",
                            (did,),
                        ).fetchall()
                        my_status = {
                            "penalty_stacks": u["penalty_stacks"],
                            "application_frozen": u["application_frozen"],
                            "freeze_reason": u["freeze_reason"],
                            "daily_loss_streak": losses,
                            "expires_at": active_grant["expires_at"] if active_grant else None,
                            "can_apply": can_apply,
                            "can_apply_early": can_apply_early,
                            "blocked_by_active_grant": blocked,
                            "user_weight_multiplier": round(mult, 4),
                            "latest_win_notice": latest_win_notice,
                            "active_grants": active_grants,
                            "active_grant": active_grant,
                            "paused_grants": paused_grants,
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
                                    "grant_status": hr["grant_status"] or "",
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
            **_lottery.db.quota_clock(ts),
            "server_now": ts,
            "config": cfg,
            "current_open_window": current_open,
            "next_window": next_upcoming,
            "next_regular_end_ts": next_regular_end_ts,
            "target_pool_window_idx": t_idx,
            "target_pool_bjt_date": target_day,
            "has_later_window_today": has_later_window_today,
            "windows": windows_out,
            "pools": pools_out,
            "my_status": my_status,
        }

    def arena_avatar_url(self, avatar: str) -> str:
        from . import lottery as _lottery

        with _lottery.db.closing(self._connect()) as conn:
            row = conn.execute("SELECT discord_id FROM discord_users WHERE avatar=? UNION ALL SELECT discord_id FROM user_standing_ledger WHERE avatar=? LIMIT 1", (avatar, avatar)).fetchone()
        if not row or not avatar:
            return ""
        import os
        cdn_base = os.environ.get("DISCORD_CDN_BASE", "https://cdn.discordapp.com").rstrip("/")
        ext = "gif" if avatar.startswith("a_") else "png"
        return f"{cdn_base}/avatars/{row[0]}/{avatar}.{ext}?size=128"

    def get_lottery_arena(self, viewer_did: str, *, sim_bucket: str = "", sim_quota: int = 0,
                          now: float | None = None) -> dict[str, Any]:
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else now
        viewer = str(viewer_did)
        state = self.get_portal_lottery_state(viewer, now=ts)
        day, opened = state["target_pool_bjt_date"], state["current_open_window"]
        idx = opened["window_idx"] if opened else -1
        cfg = state["config"]
        me = state["my_status"] or {}
        names = {p["id"]: p["display_name"] for p in state["pools"]}
        # Take one read snapshot. No DB lock is held during the simulations.
        with _lottery.db.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            users = {u["discord_id"]: u for u in conn.execute("""
                SELECT discord_id, username, global_name, avatar, daily_loss_streak, loss_streak_date,
                       penalty_stacks, application_frozen, guild_status, is_banned FROM discord_users""")}
            active = {g["discord_id"] for g in self.active_grants(
                conn, ts, draw_ts=opened["end_ts"] if opened else None)}
            pending = conn.execute("""SELECT discord_id,bucket_id,requested_quota,updated_at
                FROM lottery_applications WHERE pt_date=? AND window_idx=? AND status='pending'
                ORDER BY discord_id""", (day, idx)).fetchall()
        def losses(did):
            u = users.get(did)
            return min(10, max(0, u["daily_loss_streak"])) if u and u["loss_streak_date"] == day else 0

        def pity(did):
            return round(cfg["pity_multiplier"] ** losses(did), 2)

        def weight(did, quota, minimum):
            return _lottery.db.compute_applicant_weight(
                requested_quota=quota, min_claim=minimum, alpha=cfg["weight_alpha"],
                loss_streak=losses(did), pity_multiplier=cfg["pity_multiplier"],
                penalty_stacks=users[did]["penalty_stacks"], penalty_factor=cfg["penalty_factor"])

        def public(did):
            res = _lottery.identity(users.get(did) or {"discord_id": did}, False)
            if res.get("avatar_url"):
                token = res["avatar_url"].rsplit("/", 1)[-1]
                res["avatar_url"] = f"/api/portal/lottery/arena/avatar/{token}"
            return res

        mine = dict(applied=False, bucket_id="", bucket_name="", requested_quota=0, weight=0.0,
                    expires_at=me.get("expires_at"), can_apply_early=me.get("can_apply_early", False),
                    win_prob_pct=0.0, pity_multiplier_effective=pity(viewer),
                    daily_loss_streak=losses(viewer), penalty_stacks=me.get("penalty_stacks", 0))
        mine["penalty_factor"] = cfg["penalty_factor"] ** mine["penalty_stacks"]
        mine["effective_weight_multiplier"] = pity(viewer) * mine["penalty_factor"]
        peer_band = dict(active=False, bucket_id="", my_win_probability=0.0,
                         total_in_band=0, hidden_by_crowd=False, rivals=[])
        by_bucket = {}
        for row in pending:
            did = row["discord_id"]
            u = users.get(did)
            if (u and did not in active and not u["is_banned"] and u["guild_status"] == "active"
                    and not u["application_frozen"] and u["penalty_stacks"] < _lottery.db.FREEZE_PENALTY_STACKS):
                by_bucket.setdefault(row["bucket_id"], []).append(dict(row))
        simulation = None
        pools = []
        for pool in state["pools"]:
            bid, minimum = pool["id"], pool["min_claim"]
            avail, maximum = pool["window_pool_available"], pool["effective_max_claim"]
            apps = by_bucket.get(bid, [])
            for app in apps:
                app["weight"] = weight(app["discord_id"], app["requested_quota"], minimum)
            own = next((a for a in apps if a["discord_id"] == viewer), None)
            if opened is not None and own:
                odds = _lottery.db.estimate_bucket_win_probabilities(avail, apps)
                my_prob = odds[viewer]
                mine.update(applied=True, bucket_id=bid, bucket_name=names[bid],
                            requested_quota=own["requested_quota"], weight=round(own["weight"], 6),
                            win_prob_pct=my_prob)
                band = [a for a in apps if a["discord_id"] != viewer
                        and abs(odds[a["discord_id"]] - my_prob) <= 10.0 + 1e-9]
                peer_band.update(active=True, bucket_id=bid, my_win_probability=my_prob,
                                 total_in_band=len(band), hidden_by_crowd=len(band) > 25)
                if len(band) <= 25:
                    band.sort(key=lambda a: abs(odds[a["discord_id"]] - my_prob))
                    for app in band:
                        did = app["discord_id"]
                        peer_band["rivals"].append(dict(**public(did), requested_quota=app["requested_quota"],
                                                        win_probability=odds[did]))
            def preview(quota):
                if not pool["can_apply"] or viewer not in users or not minimum <= quota <= maximum:
                    return 0.0
                return _lottery.db.simulate_single_candidate_prob(avail, apps, viewer_did=viewer,
                    sim_quota=quota, sim_weight=weight(viewer, quota, minimum))

            demand = sum(a["requested_quota"] for a in apps)
            d_ratio = round(demand / avail, 2) if avail else (99.0 if demand else 0.0)
            pools.append({**pool, "id": bid, "display_name": names[bid], "min_claim": minimum,
                          "max_claim": pool["max_claim"], "effective_max_claim": maximum,
                          "pool_available": avail, "window_pool_available": avail,
                          "block_reason": pool["block_reason"],
                          "applicants_count": len(apps), "requested_sum": demand, "total_requested": demand,
                          "demand_ratio": d_ratio, "crowding_ratio": d_ratio,
                          "entry_prob_at_min_pct": preview(minimum),
                          "entry_prob_at_mid_pct": preview((minimum+maximum)//2),
                          "can_apply": bool(pool["can_apply"] and cfg["enabled"] and viewer not in active)})
            if sim_bucket == bid and sim_quota > 0:
                valid = pool["can_apply"] and minimum <= sim_quota <= maximum and viewer in users
                simulation = dict(bucket_id=bid, bucket_name=names[bid], requested_quota=sim_quota,
                                  weight=round(weight(viewer, sim_quota, minimum), 6) if valid else 0.0,
                                  win_prob_pct=preview(sim_quota), valid=valid)

        return dict(ok=True, **_lottery.db.quota_clock(ts), window_open=bool(opened), window=opened,
                    penalty_factor=mine["penalty_factor"], effective_weight_multiplier=mine["effective_weight_multiplier"],
                    pools=pools, my_application=mine if mine["applied"] else None, my_state=mine,
                    simulation=simulation, sim_win_prob_pct=simulation["win_prob_pct"] if simulation else None,
                    peer_band=peer_band)

    def get_admin_lottery_activity(self, *, now: float | None = None) -> dict[str, Any]:
        """Return today's lottery state plus recent applications and active grants for Admin inspection."""
        from . import lottery as _lottery

        ts = _lottery.db.time.time() if now is None else float(now)
        state = self._lottery_state(now=ts, admin=True)
        bjt_today = state["bjt_date"]
        with self._lock:
            conn = self._connect()
            try:
                apps = conn.execute(
                    """
                    SELECT a.*, u.username, u.global_name, u.avatar, u.penalty_stacks
                    FROM lottery_applications a
                    LEFT JOIN discord_users u ON u.discord_id = a.discord_id
                    WHERE a.pt_date = ? OR (a.pt_date=? AND a.status='pending')
                    ORDER BY a.window_idx DESC, a.updated_at DESC
                    LIMIT 150
                    """,
                    (bjt_today, state["target_pool_bjt_date"]),
                ).fetchall()
                grants = conn.execute(
                    """
                    SELECT g.*, u.username, u.global_name, u.avatar
                    FROM quota_grants g
                    LEFT JOIN discord_users u ON u.discord_id = g.discord_id
                    WHERE (g.window_idx>0 AND g.pt_date = ?) OR (g.status='active' AND g.expires_at > ?)
                       OR (g.window_idx<=0 AND g.pt_date=?)
                    ORDER BY g.id DESC
                    LIMIT 150
                    """,
                    (bjt_today, ts, state["pt_date"]),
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
                    "global_name": r["global_name"] or "",
                    "avatar": r["avatar"] or "",
                    "avatar_url": f"/__zy/admin/avatar/{r['avatar']}" if r["avatar"] and _lottery._AVATAR.fullmatch(r["avatar"]) else "",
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
                    "expires_at": float(r["expires_at"] or 0),
                    "is_manual": int(r["window_idx"]) == 0,
                    "label_bjt": self._grant_label(r["window_idx"]),
                    "window_idx": int(r["window_idx"]),
                    "discord_id": r["discord_id"],
                    "username": r["username"] or "",
                    "global_name": r["global_name"] or "",
                    "avatar": r["avatar"] or "",
                    "avatar_url": f"/__zy/admin/avatar/{r['avatar']}" if r["avatar"] and _lottery._AVATAR.fullmatch(r["avatar"]) else "",
                    "bucket_id": r["bucket_id"],
                    "granted_quota": int(r["granted_quota"]),
                    "used_valid": int(r["used_valid"]),
                    "returned_quota": int(r["returned_quota"]),
                    "returned_eligible": int(r["returned_eligible"]),
                    "reclaimed_quota": r["reclaimed_quota"],
                    "shortened_exempt": bool(r["shortened_exempt"]),
                    "audit_status": r["audit_status"],
                    "junk_strikes": int(r["junk_strikes"] or 0),
                    "status": r["status"],
                    "updated_at": float(r["updated_at"]),
                }
                for r in grants
            ],
        }
