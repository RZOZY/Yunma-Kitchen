from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .. import db
from .._peer.merge_rules import RETIRED_VPS_NODES_SQL
from ..identity import identity


_LOG_FROM = "FROM request_logs l LEFT JOIN discord_users u ON u.discord_id = l.discord_id"
_LOG_OK = "l.status_code >= 200 AND l.status_code < 400"
_LOG_ERR = "l.status_code >= 400 OR l.status_code <= 0"
_LOG_SEARCH_FIELDS = (
    "l.discord_id", "u.username", "u.global_name", "l.key_name", "l.model",
    "l.error_message", "l.upstream_account", "l.client_ua",
)


def _log_filters(*, model=None, status=None, search=None, member=None, key_id=None,
                 discord_id=None, pt_date=None) -> tuple[str, list[Any]]:
    clauses = []
    params = []
    for field, value in (("key_id", key_id), ("discord_id", discord_id), ("model", model), ("pt_date", pt_date)):
        if value:
            clauses.append(f"l.{field} = ?")
            params.append(value)
    kind = (status or "all").strip().lower()
    if kind in ("ok", "success"):
        clauses.append(f"({_LOG_OK})")
    elif kind in ("err", "failure"):
        clauses.append(f"({_LOG_ERR})")
    for term in (member, search):
        if term and term.strip():
            clauses.append("(" + " OR ".join(f"{f} LIKE ?" for f in _LOG_SEARCH_FIELDS) + ")")
            params.extend([f"%{term.strip()}%"] * len(_LOG_SEARCH_FIELDS))
    return " AND ".join(clauses) or "1", params


class LogsVpsMixin:
    def is_nonce_consumed(self, scope: str, nonce: str) -> bool:
        if not scope or not nonce:
            return True
        now = db.time.time()
        with self._lock, db.closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT 1 FROM admin_auth_nonces WHERE nonce=? AND expires_at>?",
                (f"{scope}:{nonce}", now),
            ).fetchone()
            return row is not None

    def consume_once_nonce(self, scope: str, nonce: str, exp: float) -> bool:
        if not scope or not nonce or not db.math.isfinite(exp):
            return False
        with self._lock, db.closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = db.time.time()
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
            SELECT {','.join(':'+key for key in columns)}
            WHERE :node_id NOT IN ({RETIRED_VPS_NODES_SQL})
            ON CONFLICT(node_id,ts) DO UPDATE SET {assignments}
            WHERE excluded.updated_at>vps_metrics_history.updated_at""",
            ({"cpu_quota_percent": 100, **row} for row in rows))

    def record_vps_metrics_sample(self, node_id: str, vps: dict, *, ts: int | None = None,
                                  now: float | None = None) -> None:
        stamp = db.time.time() if now is None else now
        minute = int((stamp if ts is None else ts) // 60) * 60
        with self._lock, db.closing(self._connect()) as conn, conn:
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
                conn.execute(f"""UPDATE vps_metrics_history SET req_ok=?,req_err=?,updated_at=?
                    WHERE node_id=? AND ts=? AND updated_at<? AND node_id NOT IN ({RETIRED_VPS_NODES_SQL})""",
                    (*counts[minute-60], stamp, node_id, minute-60, stamp))
            if stamp - self._last_metrics_prune >= 600:
                conn.execute("DELETE FROM vps_metrics_history WHERE ts<?", (int(stamp)-7*86400,))
                self._last_metrics_prune = stamp

    def latest_vps_metrics(self, *, remote=False):
        op = "!=" if remote else "="
        with db.closing(self._connect()) as conn:
            row = conn.execute(f"""SELECT * FROM vps_metrics_history WHERE node_id{op}?
                               AND node_id NOT IN ({RETIRED_VPS_NODES_SQL}) ORDER BY ts DESC LIMIT 1""",
                               (self.peer.config.node_id,)).fetchone()
            return dict(row) if row else {}

    def query_vps_metrics_history(self, range_key: str = "24h", *, now: float | None = None) -> dict:
        ranges = {"1h": (3600, 60), "24h": (86400, 900), "7d": (7*86400, 7200)}
        if range_key not in ranges:
            range_key = "24h"
        span, step = ranges[range_key]
        end = int(db.time.time() if now is None else now)
        averages = ",".join(f"AVG({key}) AS {key}" for key in self._METRICS)
        series = {}
        with db.closing(self._connect()) as conn:
            quota_map = dict(conn.execute(f"""SELECT v.node_id,v.cpu_quota_percent
                FROM vps_metrics_history v JOIN (SELECT node_id, MAX(ts) ts FROM vps_metrics_history
                WHERE ts>? AND ts<=? AND node_id NOT IN ({RETIRED_VPS_NODES_SQL})
                GROUP BY node_id) latest USING(node_id,ts)""", (end-span, end)))
            for row in conn.execute(f"""SELECT node_id, ts - ts % ? AS bucket, {averages},
                MAX(cpu_percent) AS cpu_peak, SUM(req_ok) AS req_ok, SUM(req_err) AS req_err
                FROM vps_metrics_history WHERE ts>? AND ts<=? AND node_id NOT IN ({RETIRED_VPS_NODES_SQL})
                GROUP BY node_id, bucket ORDER BY node_id, bucket""", (step, end-span, end)):
                point = dict(row)
                point["ts"] = point.pop("bucket")
                series.setdefault(point.pop("node_id"), []).append(point)
        return {"ok": True, "range": range_key, "retention_days": 7,
                "current_node": self.peer.config.node_id, "quota_map": quota_map, "series": series}

    def sync_upstream_pool_totals(self, pool_totals: dict[str, Any] | None, *, now=None,
                                  pt_date=None, watermarks=None) -> dict[str, int]:
        """Auto-register newly discovered AI Studio chat models as 1:1 pg-* entries and cache live daily capacities."""
        if not pool_totals or not isinstance(pool_totals, dict):
            return self._load_cached_upstream_caps()
        existing_ids = {b["id"].lower() for b in self.list_buckets()}
        for m_name, pt in pool_totals.items():
            if not isinstance(pt, dict):
                continue
            up = db.normalize_base_model(str(m_name))
            if up not in db.APPROVED_GOOGLE_MODELS:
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
            b_norm = db.normalize_base_model(bid)
            patterns = {db.normalize_base_model(str(p)) for p in (b.get("match_patterns") or []) if str(p).strip()}
            lim_val = 0
            for m_name, pt in pool_totals.items():
                if not isinstance(pt, dict):
                    continue
                up = db.normalize_base_model(str(m_name))
                if up == b_norm or up in patterns or str(m_name).lower() == bid.lower():
                    lim_val = max(lim_val, int(pt.get("limit") or 0))
            caps[bid] = lim_val
        self.save_matrix_snapshots(pool_totals, now=now, pt_date=pt_date, watermarks=watermarks)
        self.set_settings({"upstream_bucket_caps_json": db._json_dumps(caps)})
        return caps

    def _load_cached_upstream_caps(self) -> dict[str, int]:
        raw = self.get_setting("upstream_bucket_caps_json", "").strip()
        if not raw:
            return {}
        parsed = db._json_loads(raw, {})
        if not isinstance(parsed, dict):
            return {}
        out: dict[str, int] = {}
        for k, v in parsed.items():
            if not isinstance(v, (int, float)):
                continue
            cid = db.canonicalize_bucket_id(str(k))
            if cid:
                out[cid] = max(out.get(cid, 0), int(v))
        return out

    def has_complete_upstream_caps(self) -> bool:
        caps = self._load_cached_upstream_caps()
        if not caps:
            return False
        enabled_ids = [b["id"] for b in self.list_buckets() if b.get("enabled", True)]
        return all(bid in caps for bid in enabled_ids)

    # ------------------------------------------------------------------ Privacy-Isolated Request Logs

    def prune_old_logs(self, *, days: int = 7, now: float | None = None) -> int:
        ts = db.time.time() if now is None else float(now)
        cutoff = ts - max(1, int(days)) * 86400
        with self._lock, db.closing(self._connect()) as conn, conn:
            return conn.execute("DELETE FROM request_logs WHERE ts < ?", (cutoff,)).rowcount

    def _maybe_prune_logs(self, ts: float) -> None:
        with self._lock:
            if abs(ts - getattr(self, "_last_logs_prune", -1e18)) >= 600:
                self.prune_old_logs(now=ts)
                self._last_logs_prune = ts

    def delete_logs(self, *, pt_date: str | None = None, clear_all: bool = False) -> int:
        if pt_date:
            if clear_all or date.fromisoformat(pt_date).isoformat() != pt_date:
                raise ValueError("请选择单个日期或全部清空")
        elif not clear_all:
            raise ValueError("请指定日期 YYYY-MM-DD 或 all=true")
        with self._lock, db.closing(self._connect()) as conn, conn:
            if clear_all:
                return conn.execute("DELETE FROM request_logs").rowcount
            return conn.execute("DELETE FROM request_logs WHERE pt_date = ?", (pt_date,)).rowcount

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
        est_input_tokens: int = 0,
        ticket_cost: int = 0,
        upstream_total_tokens: int = 0,
        upstream_retries: int = 0,
        billed_tickets: int | None = None,
        now: float | None = None,
    ) -> int:
        ts = db.time.time() if now is None else float(now)
        self._maybe_prune_logs(ts)
        pt_day = db.pt_date_key(ts)
        bid = bucket_id or db.resolve_bucket(model, self.list_buckets())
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
                     request_payload, response_payload, client_ua, client_ip, ua_flagged, est_input_tokens, ticket_cost,
                     upstream_total_tokens, upstream_retries, billed_tickets)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        int(est_input_tokens), int(ticket_cost),
                        int(upstream_total_tokens), int(upstream_retries),
                        int(ticket_cost if billed_tickets is None else billed_tickets),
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
        ts = db.time.time() if now is None else float(now)
        did = str(discord_id or "").strip()
        if not did or range_mode not in ("current_cycle", "previous_cycle", "last_24h", "all"):
            raise ValueError("无效的用户或查询范围")
        if status_filter not in ("all", "success", "failure") or protocol not in ("", "openai", "gemini"):
            raise ValueError("无效的状态或协议")
        limit = max(1, min(int(limit), 300))
        clauses = ["discord_id=?"]
        args: list[Any] = [did]
        if range_mode in ("current_cycle", "previous_cycle"):
            day = db.date.fromisoformat(db.pt_date_key(ts))
            if range_mode == "previous_cycle":
                day -= db.timedelta(days=1)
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
                        total_tokens, est_input_tokens, ticket_cost, upstream_total_tokens, upstream_retries,
                        billed_tickets, error_type, error_message FROM request_logs WHERE {filtered}
                        ORDER BY ts DESC, id DESC LIMIT ?""", [*args, limit],
                )]
                for row in records:
                    for flag in ("ok", "is_stream", "is_cache"):
                        row[flag] = bool(row[flag])
                history = [dict(row) for row in conn.execute(
                    """SELECT a.id, a.updated_at AS ts, a.pt_date, a.window_idx, a.bucket_id,
                           a.requested_quota, a.granted_quota, a.status, a.note, a.created_at, a.updated_at,
                           COALESCE(g.used_valid,0) AS used_valid, COALESCE(g.returned_quota,0) AS returned_quota,
                           g.status AS grant_status, g.audit_status, COALESCE(g.calls_valid,0) AS calls_valid,
                           COALESCE(g.orphaned_locked_quota,0) AS orphaned_locked_quota
                       FROM lottery_applications a LEFT JOIN quota_grants g
                         ON g.discord_id=a.discord_id AND g.pt_date=a.pt_date AND g.window_idx=a.window_idx
                         AND g.bucket_id=a.bucket_id AND g.window_idx<>0
                       WHERE a.discord_id=?
                       UNION ALL
                       SELECT id, created_at, pt_date, window_idx, bucket_id, granted_quota, granted_quota,
                           'direct', CASE WHEN window_idx < 0 THEN '系统退票补偿' ELSE '管理员直发' END,
                           created_at, updated_at, used_valid, returned_quota, status,
                           audit_status, calls_valid, orphaned_locked_quota
                       FROM quota_grants WHERE discord_id=? AND window_idx<=0
                       ORDER BY ts DESC, id DESC LIMIT 60""", (did, did),
                )]
            finally:
                conn.close()
        return {
            "ok": True,
            "pt_date": db.pt_date_key(ts),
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
        status: str | None = None,
        member: str | None = None,
        pt_date: str | None = None,
        limit: int = 100,
        include_payload: bool = False,
    ) -> list[dict[str, Any]]:
        where, params = _log_filters(
            key_id=key_id, discord_id=discord_id, model=model, status=status,
            member=member, search=search, pt_date=pt_date,
        )
        lim = max(1, min(int(limit), 500))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"""SELECT l.*, u.username, u.global_name, u.avatar {_LOG_FROM}
                        WHERE {where} ORDER BY l.ts DESC, l.id DESC LIMIT ?""",
                    (*params, lim),
                ).fetchall()
                out = []
                for r in rows:
                    id_info = identity(r, admin=True) if r["discord_id"] else {
                        "display_name": r["key_name"] or "",
                        "username": "",
                        "handle": "",
                        "sub_label": "",
                        "member_ref": "",
                        "avatar_url": "",
                    }
                    item = {
                        "id": int(r["id"]),
                        "ts": float(r["ts"]),
                        "pt_date": r["pt_date"],
                        "key_id": r["key_id"],
                        "key_name": r["key_name"],
                        "discord_id": r["discord_id"],
                        "member_ref": id_info["member_ref"],
                        "username": r["username"] or "",
                        "global_name": r["global_name"] or "",
                        "display_name": id_info["display_name"],
                        "handle": id_info.get("handle", ""),
                        "sub_label": id_info.get("sub_label", ""),
                        "avatar": r["avatar"] or "",
                        "avatar_url": id_info["avatar_url"],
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
                        "est_input_tokens": int(r["est_input_tokens"] or 0),
                        "ticket_cost": int(r["ticket_cost"] or 0),
                        "upstream_total_tokens": int(r["upstream_total_tokens"]),
                        "upstream_retries": int(r["upstream_retries"]),
                        "billed_tickets": int(r["billed_tickets"]),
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

    def get_logs_daily_summary(
        self, *, days: int = 7, model: str | None = None, status: str | None = None,
        search: str | None = None, member: str | None = None, now: float | None = None,
    ) -> dict[str, Any]:
        today = db.pt_date_key(now)
        first = date.fromisoformat(today) - timedelta(days=max(1, min(7, int(days))) - 1)
        where, params = _log_filters(model=model, status=status, search=search, member=member)
        with self._lock, db.closing(self._connect()) as conn:
            rows = conn.execute(
                f"""SELECT l.pt_date, COUNT(*) AS total, COUNT(*) FILTER (WHERE {_LOG_OK}) AS ok,
                           COUNT(*) FILTER (WHERE {_LOG_ERR}) AS err
                    {_LOG_FROM} WHERE l.pt_date BETWEEN ? AND ? AND {where}
                    GROUP BY l.pt_date ORDER BY l.pt_date DESC""",
                (first.isoformat(), today, *params),
            ).fetchall()
        return {"today_date": today, "daily_groups": [dict(row) for row in rows]}

    def get_dashboard_summary(self, *, now: float | None = None) -> dict[str, Any]:
        ts = db.time.time() if now is None else float(now)
        pt_day = db.pt_date_key(ts)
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
                    "SELECT COUNT(*) FROM discord_users WHERE (ua_flag_count > 0 OR code_strike_count > 0) AND is_banned = 0"
                ).fetchone()[0]
                frozen_users = conn.execute(
                    "SELECT COUNT(*) FROM discord_users WHERE (application_frozen = 1 OR penalty_stacks >= ?) AND is_banned = 0",
                    (db.FREEZE_PENALTY_STACKS,),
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
                    **db.quota_clock(ts),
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
