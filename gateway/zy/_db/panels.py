"""Read-only paged views and transactional ticket actions."""
import time
from collections import deque
from contextlib import closing

from .. import db
from ..time_utils import bjt_date_key


def panel(store, kind, page, page_size, q="", status="", bucket_id="", source="", appeal_type="", risk="all"):
    table = {"grants": "quota_grants", "applications": "lottery_applications",
             "appeals": "penalty_appeals", "penalties": "discord_users"}[kind]
    page, size = max(1, page), min(500, max(1, page_size))
    fields = "a.*" if kind != "penalties" else """a.discord_id,a.code_strike_count,a.penalty_stacks,
        a.application_frozen,a.freeze_source,a.freeze_reason,a.is_banned,a.ban_reason,a.last_violation_at,
        a.last_decay_at,a.ua_flag_count,a.last_risk_reason,a.updated_at"""
    conditions, args = ["1"], []
    if kind in ("grants", "applications"):
        now = time.time()
        conditions.append("((a.window_idx>0 AND a.pt_date=?) OR (a.window_idx<=0 AND a.pt_date=?))")
        args.extend((bjt_date_key(now), db.pt_date_key(now)))
        if bucket_id:
            conditions.append("a.bucket_id=?")
            args.append(bucket_id)
        if source:
            conditions.append({"manual": "a.window_idx=0", "compensation": "a.window_idx<0",
                               "lottery": "a.window_idx>0"}[source])
    elif kind == "appeals" and appeal_type:
        conditions.append("a.appeal_type=?")
        args.append(appeal_type)
    elif kind == "penalties":
        conditions.append({"all": "(a.application_frozen OR a.penalty_stacks OR a.code_strike_count OR a.is_banned OR a.ua_flag_count)",
                           "frozen": "a.application_frozen", "has_debuff": "a.penalty_stacks>0",
                           "has_code_strike": "a.code_strike_count>0", "banned": "a.is_banned"}[risk])
    if status and status != "all":
        conditions.append("a.status=?")
        args.append(status)
    if q.strip():
        clean_q = q.strip().casefold()
        matched_did = ""
        if clean_q.startswith("m_") and len(clean_q) == 14:
            try:
                from ..identity import resolve
                matched_did = resolve(store, clean_q)
            except Exception:
                pass
        conditions.append("""(instr(lower(COALESCE(u.global_name,l.global_name)),?) OR
            instr(lower('@'||COALESCE(u.username,l.username)),?) OR
            instr(lower(COALESCE(u.username,l.username)),?) OR
            a.discord_id=? OR (? != '' AND a.discord_id=?))""")
        args.extend([clean_q, clean_q, clean_q.lstrip("@"), clean_q, matched_did, matched_did])
    sql = f"""FROM {table} a LEFT JOIN discord_users u USING(discord_id)
        LEFT JOIN user_standing_ledger l USING(discord_id) WHERE {" AND ".join(conditions)}"""
    order = "a.updated_at DESC,a.discord_id" if kind == "penalties" else "a.id DESC"
    with closing(store._connect()) as conn:
        conn.execute("BEGIN")
        total = conn.execute("SELECT COUNT(*) " + sql, args).fetchone()[0]
        summary = {} if kind == "penalties" else dict(conn.execute("SELECT a.status, COUNT(*) " + sql + " GROUP BY a.status", args))
        rows = conn.execute(f"""SELECT {fields},COALESCE(u.username,l.username) username,
            COALESCE(u.global_name,l.global_name) global_name,COALESCE(u.avatar,l.avatar) avatar,
            COALESCE(u.penalty_stacks,l.penalty_stacks,0) current_stacks,
            COALESCE(u.application_frozen,l.application_frozen,0) current_frozen
            {sql} ORDER BY {order} LIMIT ? OFFSET ?""", (*args, size, (page-1)*size))
        items = [dict(r) for r in rows]
    for item in items:
        if kind == "appeals":
            item["events_snapshot"] = db._json_loads(item.pop("events_snapshot_json"), [])
        if "window_idx" in item:
            item["is_manual"] = item["window_idx"] == 0
            item["source"] = "compensation" if item["window_idx"] < 0 else "manual" if item["is_manual"] else "lottery"
            item["penalty_stacks"] = item["current_stacks"]
    return dict(ok=True, kind=kind, items=items, summary=dict(summary, total=total),
                pagination=dict(page=page, page_size=size, total=total))


def direct(store, did, body, source=None, *, batch=None, now=None):
    quota = int(body.get("quota", 10))
    if quota < 1:
        raise ValueError("额度必须大于零")
    return store.grant_direct_ticket(did, body.get("bucket_id") or "", quota,
        expire_mode=body.get("expire_mode", "cycle"), duration_minutes=body.get("duration_minutes"),
        expires_at=body.get("expires_at") or 0, compensate_from=source, _batch=batch, now=now)


_BATCH_RESULTS = object()


def _compensate_direct(store, body, item_id):
    # The HTTP batch handler calls lottery_action once per valid ID with the
    # same request dict. Execute once, then deliver each result in request order.
    # An object key cannot be supplied by a JSON client.
    if _BATCH_RESULTS not in body:
        kind = body.get("kind", "grants")
        table = {"applications": "lottery_applications", "grants": "quota_grants"}[kind]
        results = deque()
        with store._direct_batch() as batch:
            conn, _ = batch
            ts = time.time()
            for raw in body.get("ids") or [item_id]:
                if isinstance(raw, bool) or not str(raw).isdecimal():
                    continue
                try:
                    source_id = int(raw)
                except ValueError:
                    continue
                conn.execute("SAVEPOINT compensation")
                try:
                    row = conn.execute(f"SELECT discord_id,bucket_id FROM {table} WHERE id=?", (source_id,)).fetchone()
                    if not row:
                        raise ValueError("未找到记录")
                    result = direct(store, row[0], {"bucket_id": row[1], **body}, (kind, source_id),
                                    batch=batch, now=ts)
                except (TypeError, ValueError, KeyError, OverflowError) as exc:
                    conn.execute("ROLLBACK TO compensation")
                    result = ValueError(str(exc))
                conn.execute("RELEASE compensation")
                results.append((source_id, result))
        body[_BATCH_RESULTS] = results
    results = body[_BATCH_RESULTS]
    if not results or results[0][0] != item_id:
        raise ValueError("记录编号无效")
    _, result = results.popleft()
    if not results:
        del body[_BATCH_RESULTS]
    if isinstance(result, ValueError):
        raise result
    return result


def lottery_action(store, body, item_id):
    action, ts = body["action"], time.time()
    if action == "compensate_direct":
        return _compensate_direct(store, body, item_id)
    with store._lock, closing(store._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if action == "cancel_applications":
            return conn.execute("""UPDATE lottery_applications SET status='cancelled',updated_at=?
                WHERE id=? AND status='pending'""", (ts, item_id)).rowcount
        if store.has_grant_inflight(item_id, conn=conn):
            raise ValueError("有在途请求")
        exempt = bool(body.get("exempt_audit", True))
        return conn.execute("""UPDATE quota_grants SET status='revoked_admin',updated_at=?,
            returned_quota=MAX(0,granted_quota-used_valid-orphaned_locked_quota),
            returned_eligible=CASE WHEN ? THEN MAX(0,granted_quota-used_valid-orphaned_locked_quota) ELSE returned_eligible END,
            audit_status=CASE WHEN ? THEN 'exempt_admin' ELSE audit_status END
            WHERE id=? AND status='active'""", (ts, exempt, exempt, item_id)).rowcount
