"""Replication rules. All SQL runs on the caller's locked connection."""
from __future__ import annotations

import math
import re
import sqlite3
import time


RETENTION_SEC = 30 * 86400
_ARCHIVE_KEY = "shard_archive_cutoff_pt"
_LEASE_CUTOFF_KEY = "lease_retention_cutoff_ts"
_GRANT_COUNTERS = ("used_valid", "calls_valid", "junk_strikes")
_LOCAL_SETTINGS = ("tunnel_mode", "tunnel_token", "v304_purged_azure_hk")
# Only these kinds expire after confirmation. VPS retirements are permanent.
_TRANSIENT_TOMBSTONES = ("lottery_app", "observed_ua")
RETIRED_VPS_NODES_SQL = "SELECT entity_key FROM peer_tombstones WHERE entity_type='retired_vps_node'"
_TABLES = {
    "system_settings": ("key",),
    "admin_passkeys": ("id",),
    "admin_auth_nonces": ("nonce",),
    "admin_unlock_leases": ("lease_id",),
    "quota_tiers": ("id",),
    "model_buckets": ("id",),
    "user_standing_ledger": ("discord_id",),
    "discord_users": ("discord_id",),
    "api_keys": ("key_id",),
    "lottery_windows": ("pt_date", "window_idx"),
    "lottery_applications": ("pt_date", "window_idx", "discord_id"),
    "quota_grant_leases": ("lease_id",),
    "quota_lease_refunds": ("lease_id",),
    "quota_grants": ("pt_date", "window_idx", "discord_id", "bucket_id"),
    "penalty_events": ("uid",),
    "penalty_appeals": ("uid",),
    "discord_pre_blacklist": ("entry_uid",),
    "ui_layout_subjects": ("subject_key", "surface"),
    "ui_layout_prefs": ("subject_key", "surface", "page_id", "panel_id"),
}
_PURGE_CLOCKS = {
    "discord_users": ("created_at",), "api_keys": ("created_at",),
    "user_standing_ledger": ("updated_at",), "penalty_events": ("created_at",),
    "penalty_appeals": ("created_at", "resolved_at"),
}
_CLOCKS = {"user_standing_ledger": "updated_at", "lottery_windows": "MAX(created_at,settled_at)", "penalty_events": "created_at",
           "penalty_appeals": "MAX(created_at,resolved_at)",
           "peer_tombstones": "deleted_at"}
_COUNTERS = {
    "daily_usage": ("daily_usage", ("subject_id", "pt_date", "bucket_id"), "success_count", "error_count"),
    "quota_grant": ("quota_grants", _TABLES["quota_grants"], "used_valid", "junk_strikes"),
    "api_key_used": ("api_keys", ("key_id",), "total_used", None),
}


def _where(keys):
    return " AND ".join(k + "=?" for k in keys)


def _key(row, keys):
    return "|".join(str(row[k]) for k in keys)


def _valid_layout_row(table, row):
    from .. import peer_sync

    surface, node, ts = row["surface"], row["origin_node"], row["updated_at"]
    if (not peer_sync.valid_subject(row["subject_key"], surface)
            or not isinstance(node, str) or (node and not peer_sync._NODE.fullmatch(node))
            or type(ts) not in (int, float) or not 0 <= ts < 2**53):
        return False
    for name, minimum in (("subject_gen", 1), ("reset_epoch", 0)):
        if type(row[name]) is not int or not minimum <= row[name] < 2**53:
            return False
    if table == "ui_layout_subjects":
        return (type(row["purged"]) is int and row["purged"] in (0, 1)
                and (not row["purged"] or (surface == "portal" and row["reset_epoch"] == 0)))
    rev = row["revision"]
    return (type(rev) is int and 1 <= rev < 2**53
            and (rev != 1 or (row["subject_gen"] == 1 and row["reset_epoch"] == 0))
            and peer_sync.valid_panel(surface, row, seed=rev == 1))


def _subject_rank(row):
    return (row["subject_gen"], row["purged"], 0 if row["purged"] else row["reset_epoch"],
            row["updated_at"], row["origin_node"])


def _layout_rank(row):
    # Imports sort by earliest time. Explicit writes always outrank imports.
    stamp = -row["updated_at"] if row["revision"] == 1 else row["updated_at"]
    return (row["subject_gen"], row["reset_epoch"], row["revision"], stamp, row["origin_node"], row["pin_mode"])


def _accept_layout_version(conn, row):
    from .. import peer_sync

    key, surface = row["subject_key"], row["surface"]
    subject = peer_sync.layout_subject(conn, key, surface) or {}
    barrier = subject.get("subject_gen", 1), subject.get("reset_epoch", 0)
    version = row["subject_gen"], row["reset_epoch"]
    if version < barrier or (subject.get("purged") and version[0] <= barrier[0]):
        return False
    if version > barrier:
        # A delta can carry a panel without the subject that advanced its barrier.
        peer_sync.save_subject(conn, key, surface, version[0], 0, version[1], row["origin_node"], row["updated_at"])
    return True


def _grant_status_rank(status):
    if status.startswith("revoked_"):
        return 5
    if status in ("returned", "released"):
        return 4
    return {"active": 0, "exhausted": 1, "expired": 2}.get(status, 3)


def _archive_cutoff(conn):
    row = conn.execute("SELECT value FROM system_settings WHERE key=?", (_ARCHIVE_KEY,)).fetchone()
    return row[0] if row else ""


def _archive_shards(conn, cutoff_pt, now):
    """Finalize counters before publishing the boundary, in the caller's write transaction."""
    previous = _archive_cutoff(conn)
    cutoff_pt = max(previous, cutoff_pt)
    natural = "||'|'||".join("g." + key for key in _TABLES["quota_grants"])
    # Revisit older grants that still had a reservation or were active on a prior sweep.
    grants = conn.execute(f"""
        SELECT {natural} FROM quota_grants g
        WHERE g.pt_date<? AND g.status!='active'
          AND NOT EXISTS (SELECT 1 FROM quota_grant_leases l
                          WHERE l.natural_key={natural} AND l.state='reserved')
          AND (g.pt_date>=? OR EXISTS (SELECT 1 FROM peer_usage_shards u
                  WHERE u.shard_kind='quota_grant' AND u.natural_key={natural})
               OR EXISTS (SELECT 1 FROM peer_grant_call_shards c WHERE c.natural_key={natural}))
        """, (cutoff_pt, previous)).fetchall()
    for (key,) in grants:
        _materialize(conn, "quota_grant", key, cutoff_pt=cutoff_pt)
    if cutoff_pt > previous:
        conn.execute("""INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                     (_ARCHIVE_KEY, cutoff_pt, now))
    conn.execute("DELETE FROM daily_usage WHERE pt_date<?", (cutoff_pt,))
    conn.execute("""DELETE FROM peer_usage_shards WHERE shard_kind='daily_usage'
        AND substr(natural_key,instr(natural_key,'|')+1,10)<?""", (cutoff_pt,))
    _discard_grant_shards(conn, grants)


def _discard_grant_shards(conn, grants):
    conn.executemany("DELETE FROM peer_usage_shards WHERE shard_kind='quota_grant' AND natural_key=?", grants)
    conn.executemany("DELETE FROM peer_grant_call_shards WHERE natural_key=?", grants)


def _seed(conn, node):
    from .. import peer_sync

    # Convert manual subjects once; local AUTOINCREMENT values have no peer meaning.
    conn.execute("""UPDATE daily_usage SET subject_id='key:'||(
        SELECT key_id FROM api_keys WHERE subject_id='key:'||api_keys.id)
        WHERE EXISTS(SELECT 1 FROM api_keys WHERE subject_id='key:'||api_keys.id)""")
    cutoff_pt = _archive_cutoff(conn)
    for kind, (table, keys, a, b) in peer_sync._COUNTERS.items():
        natural = "||'|'||".join("t." + k for k in keys)
        date_filter = "" if kind == "api_key_used" else "t.pt_date>=:cutoff AND"
        conn.execute(f"""INSERT INTO peer_usage_shards
            SELECT :node, :kind, {natural}, SUM({a}), SUM({b or '0'}), MAX(t.updated_at)
            FROM {table} t WHERE {date_filter} NOT EXISTS (
                SELECT 1 FROM peer_usage_shards WHERE shard_kind=:kind AND natural_key={natural})
            GROUP BY {natural}""", {"node": node, "kind": kind, "cutoff": cutoff_pt})


def _materialize(conn, kind, natural, *, cutoff_pt=None):
    from .. import peer_sync

    table, keys, a, b = peer_sync._COUNTERS[kind]
    values = natural.split("|")
    if len(values) != len(keys):
        raise ValueError("Bad counter key")
    if kind == "quota_grant":
        from ..db import pt_date_key

        # Subtract two-ticket costs per origin, leaving legacy usage at one call per ticket.
        used, calls, junk = conn.execute("""
            SELECT SUM(u.count_a),
                   COALESCE(SUM(MAX(0, u.count_a - COALESCE(c.v24_cost,0)) + COALESCE(c.v24_calls,0)),0),
                   COALESCE(SUM(u.count_b),0)
            FROM peer_usage_shards u LEFT JOIN peer_grant_call_shards c
              ON c.origin_node=u.origin_node AND c.natural_key=u.natural_key
            WHERE u.shard_kind='quota_grant' AND u.natural_key=?""", (natural,)).fetchone()
        used = used or 0
        if cutoff_pt is None:
            cutoff_pt = _archive_cutoff(conn)
        if values[0] < cutoff_pt:
            # A standby may still have only a prefix of the archived shards.
            # The row already includes the authoritative summary, if supplied.
            totals = conn.execute(f"""SELECT used_valid,calls_valid,junk_strikes
                FROM quota_grants WHERE {peer_sync._where(keys)}""", values).fetchone()
            if totals is None:
                return
            used, calls, junk = map(max, totals, (used, calls, junk))
        # A grant can be frozen before its first successful call.
        locked = conn.execute("""SELECT COALESCE(SUM(cost),0) FROM quota_grant_leases
            WHERE natural_key=? AND state='orphaned_locked'""", (natural,)).fetchone()[0]
        now = time.time()
        # A late debit or lock can reduce a refund, never turn a reclaim into one.
        conn.execute(f"""UPDATE quota_grants SET used_valid=?, calls_valid=?, junk_strikes=?,
            orphaned_locked_quota=?,
            returned_quota=MIN(returned_quota,MAX(0,granted_quota-reclaimed_quota-?)),
            returned_eligible=MIN(returned_eligible,returned_quota,MAX(0,granted_quota-reclaimed_quota-?)),
            status=CASE WHEN status='active' AND ?>=granted_quota-returned_quota-reclaimed_quota
                        THEN 'exhausted'
                        WHEN status='exhausted' AND orphaned_locked_quota>?
                          AND ?<granted_quota-returned_quota-reclaimed_quota
                          AND (expires_at>? OR (expires_at<=0 AND pt_date=?))
                        THEN 'active' ELSE status END
            WHERE {peer_sync._where(keys)}""",
            (used, calls, junk, locked, used+locked, used+locked, used+locked,
             locked, used+locked, now, pt_date_key(now), *values))
        return
    x, y, stamp = conn.execute("""SELECT SUM(count_a),SUM(count_b),MAX(updated_at)
        FROM peer_usage_shards WHERE shard_kind=? AND natural_key=?""", (kind, natural)).fetchone()
    if x is None:
        return
    if kind == "daily_usage":
        conn.execute("""INSERT INTO daily_usage VALUES(?,?,?,?,?,?)
            ON CONFLICT(subject_id,pt_date,bucket_id) DO UPDATE SET
            success_count=excluded.success_count,error_count=excluded.error_count,updated_at=excluded.updated_at""",
                     (*values, x, y, stamp))
    else:
        conn.execute("UPDATE api_keys SET total_used=? WHERE key_id=?", (x, natural))


def _merge_pre_blacklist_locked(store, conn, row, current, gone):
    uid, did = row["entry_uid"], row.get("discord_id")
    if not re.fullmatch(r"[0-9]{15,22}", did or "") or ("pre_blacklist", uid) in gone:
        return
    if current and current["discord_id"] != did:
        # Entry identities are immutable, including across rolling upgrades.
        return
    local = current or conn.execute("""SELECT * FROM discord_pre_blacklist
        WHERE discord_id=? AND discord_id!=''""", (did,)).fetchone()
    merged = row
    if local:
        winner, loser = sorted((local, row), key=lambda v: v["entry_uid"])
        if winner["entry_uid"] != loser["entry_uid"]:
            ts = time.time()
            store._remove_pre_blacklist_locked(conn, loser, ts, "merge", winner["entry_uid"])
            gone["pre_blacklist", loser["entry_uid"]] = ts
        latest = max((local, row), key=lambda v: (v["updated_at"], v["last_hit_at"],
                                                   v["username_norm"], v["reason"]))
        merged = dict(latest, entry_uid=winner["entry_uid"])
        for field in ("hit_count", "last_hit_at", "updated_at", "locked_at", "created_at"):
            merged[field] = max(local[field], row[field])
    conn.execute("""INSERT INTO discord_pre_blacklist
        (entry_uid,username_norm,discord_id,reason,hit_count,last_hit_at,locked_at,created_at,updated_at)
        VALUES(:entry_uid,:username_norm,:discord_id,:reason,:hit_count,:last_hit_at,:locked_at,:created_at,:updated_at)
        ON CONFLICT(entry_uid) DO UPDATE SET username_norm=excluded.username_norm,
        reason=excluded.reason,hit_count=excluded.hit_count,
        last_hit_at=excluded.last_hit_at,locked_at=excluded.locked_at,
        created_at=excluded.created_at,updated_at=excluded.updated_at""", merged)


def _enforce_pre_blacklist_locked(store, conn, snapshot, invalidated):
    # Run after materializing usage so a newly imported grant returns only its unused balance.
    if not conn.execute("SELECT 1 FROM discord_pre_blacklist LIMIT 1").fetchone():
        return
    affected = {r["discord_id"] for table in ("discord_pre_blacklist", "discord_users", "api_keys",
                                              "lottery_applications", "quota_grants")
                for r in snapshot.get(table, []) if r.get("discord_id")}
    ts = time.time()
    locked = conn.execute("SELECT discord_id FROM discord_pre_blacklist")
    for did in affected.intersection(r[0] for r in locked):
        store._evict_for_pre_blacklist_locked(conn, did, ts, newly_blocked=did not in invalidated)


def _apply_tombstones(store, conn, gone):
    from .. import peer_sync

    if any(kind == "member_purge" for kind, _ in gone):
        # A permanent tombstone must not cause a separate scan of each history table per member.
        for table, clocks in peer_sync._PURGE_CLOCKS.items():
            cutoff = " AND ".join(f"{table}.{field}<=deleted_at" for field in clocks)
            conn.execute(f"""DELETE FROM {table} WHERE EXISTS (SELECT 1 FROM peer_tombstones
                WHERE entity_type='member_purge' AND entity_key={table}.discord_id AND {cutoff})""")
        store._release_purged_grants_locked(conn)
    invalidated = {r[0] for r in conn.execute(
        "SELECT discord_id FROM discord_pre_blacklist WHERE discord_id!=''")}
    conn.execute("""DELETE FROM discord_pre_blacklist WHERE entry_uid IN
                 (SELECT entity_key FROM peer_tombstones WHERE entity_type='pre_blacklist')""")
    conn.execute("DELETE FROM admin_auth_nonces WHERE expires_at<=?", (time.time(),))
    conn.execute("""DELETE FROM admin_passkeys WHERE id IN
                 (SELECT entity_key FROM peer_tombstones WHERE entity_type='admin_passkey')""")
    conn.execute("""DELETE FROM discord_users WHERE EXISTS (SELECT 1 FROM peer_tombstones
        WHERE entity_type='discord_user' AND entity_key=discord_users.discord_id
        AND deleted_at>=discord_users.created_at)""")
    conn.execute("""DELETE FROM api_keys WHERE EXISTS (SELECT 1 FROM peer_tombstones
        WHERE deleted_at>=api_keys.created_at AND (
            (entity_type='api_key' AND entity_key=api_keys.key_id) OR
            (entity_type='discord_user' AND entity_key=api_keys.discord_id)))""")
    conn.execute("""DELETE FROM observed_user_agents WHERE EXISTS (SELECT 1 FROM peer_tombstones
        WHERE entity_type='observed_ua' AND entity_key=observed_user_agents.user_agent AND deleted_at>=observed_user_agents.last_seen)""")
    return invalidated


def _archived_grant_updates(row, current):
    """A final summary can advance without advancing the grant's metadata clock."""
    if current is None or int(row.get("grant_gen") or 1) < int(current["grant_gen"] or 1):
        return {}
    return {key: row[key] for key in _GRANT_COUNTERS if row.get(key, 0) > current[key]}


def _prepare_grant(row, current, cutoff_pt, *, authoritative_archive=False):
    """Keep the winning grant generation and leave usage to the shards."""
    from .. import peer_sync

    if current:
        inc_gen = int(row.get("grant_gen") or 1)
        cur_gen = int(current["grant_gen"] or 1)
        if inc_gen < cur_gen:
            return False
        if inc_gen == cur_gen:
            from ..db import pt_date_key

            # A real debit or new lock will exhaust the grant during materialization.
            limit = row["granted_quota"] - row["returned_quota"] - row.get("reclaimed_quota", 0)
            if (not authoritative_archive and current["status"] == "active" and row["status"] == "exhausted"
                    and current["used_valid"] + current["orphaned_locked_quota"] < limit):
                return False
            now = time.time()
            restored = (current["status"] == "exhausted" and row["status"] == "active"
                        and current["orphaned_locked_quota"] > row.get("orphaned_locked_quota", 0)
                        and (row["expires_at"] > now if row["expires_at"] > 0 else row["pt_date"] == pt_date_key(now)))
            # Reclaim and terminal lease replay can share one clock tick.
            if not restored and (peer_sync._grant_status_rank(row["status"]), row["updated_at"],
                    row["audit_status"] != "pending", row.get("reclaimed_quota", 0)) <= (
                    peer_sync._grant_status_rank(current["status"]), current["updated_at"],
                    current["audit_status"] != "pending", current["reclaimed_quota"]):
                return False
            row["reclaimed_quota"] = max(current["reclaimed_quota"], row.get("reclaimed_quota", 0))
            if current["shortened_exempt"]:
                row["shortened_exempt"] = 1
                row["expires_at"] = current["expires_at"] if not row["expires_at"] else min(
                    current["expires_at"], row["expires_at"])
            if current["audit_status"] == "exempt_upstream_exhausted":
                row["audit_status"] = "exempt_upstream_exhausted"
    row.pop("orphaned_locked_quota", None)
    if current or row["pt_date"] >= cutoff_pt:
        for field in _GRANT_COUNTERS:
            row.pop(field, None)
    return True


def _prepare_passkey(row, current, gone):
    # A late assertion on the other node cannot resurrect a revoked key.
    if ("admin_passkey", row["id"]) in gone:
        return False
    if current:
        if current["public_key_b64"] != row["public_key_b64"]:
            raise ValueError("peer credential conflict")
        if current["rp_id"] and row.get("rp_id") and current["rp_id"] != row["rp_id"]:
            raise ValueError("peer credential RP conflict")
        for col in ("rp_id", "attachment"):
            row[col] = current[col] or row.get(col) or ""
        for col in ("sign_count", "last_used_at", "updated_at"):
            row[col] = max(current[col], row[col])
    return True


def _merge_unlock_lease(row, current, fenced_epoch):
    # Revocation crosses epoch boundaries. Ordinary replication cannot
    # change a lease's identity, version or epoch, even with a newer clock.
    if current["revoked_at"] > 0:
        return None
    if current["admin_ver"] != row["admin_ver"] or current["write_epoch"] != row["write_epoch"]:
        if row["revoked_at"] > 0:
            return dict(revoked_at=row["revoked_at"], revoked_reason=row["revoked_reason"],
                        updated_at=max(current["updated_at"], row["updated_at"]))
        # Only the old writer's final, fenced snapshot can transfer a lease.
        if (current["admin_ver"] == row["admin_ver"] and row["write_epoch"] == fenced_epoch
                and current["write_epoch"] < fenced_epoch):
            return row
        return None
    merged = {col: max(current[col], row[col]) for col in ("last_active_at", "expires_at", "updated_at")}
    merged["trusted"] = max(current["trusted"], row.get("trusted", 0))
    if row["revoked_at"] > 0:
        merged.update(revoked_at=row["revoked_at"], revoked_reason=row["revoked_reason"])
    for field in ("device_label", "ip_masked"):
        if row.get(field) and (row["updated_at"] > current["updated_at"] or not current[field]):
            merged[field] = row[field]
    return merged if any(current[col] != value for col, value in merged.items()) else None


def _window_rank(w):
    return (w["status"] == "settled", w["settled_at"], w["created_at"], w["seed_hash"])


def _accept_application(conn, row, current, values, gone):
    final = {"won", "lost", "disqualified"}
    if current and ((current["status"] in final and row["status"] not in final)
                    or (not (row["status"] in final and current["status"] not in final)
                        and current["updated_at"] >= row["updated_at"])):
        return False
    if row["status"] not in final:
        if gone.get(("lottery_app", ":".join(map(str, values))), -1) >= row["updated_at"]:
            return False
        if conn.execute("""SELECT 1 FROM lottery_windows
                WHERE pt_date=? AND window_idx=? AND status='settled'""", values[:2]).fetchone():
            return False
    return True


def _incoming_rows(conn, table, keys, snapshot, gone):
    """Filter and normalize each row immediately before comparing it with local state."""
    from .. import peer_sync

    # Peers may run different schema versions. Keep local surrogate IDs local.
    table_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if "id" not in keys:
        table_cols.discard("id")
    incoming_rows = snapshot.get(table, [])
    if table == "quota_grant_leases" and incoming_rows:
        cutoff_ts = time.time() - RETENTION_SEC
        # system_settings merges first, including a higher boundary in this very snapshot.
        setting = conn.execute("SELECT value FROM system_settings WHERE key=?", (_LEASE_CUTOFF_KEY,)).fetchone()
        effective_lease_cutoff_ts = float(setting[0]) if setting else 0.0
        # The historical refund ledger is bounded. Read it once per batch of leases.
        refunded = {r[0] for r in conn.execute("SELECT lease_id FROM quota_lease_refunds")}
        incoming_refunds = {r["lease_id"] for r in snapshot.get("quota_lease_refunds", ())}
    layout = table in ("ui_layout_subjects", "ui_layout_prefs")
    if layout and not isinstance(incoming_rows, (list, tuple)):
        return
    for incoming in incoming_rows:
        if layout:
            if isinstance(incoming, sqlite3.Row):
                incoming = dict(incoming)
            if (not isinstance(incoming, dict) or not table_cols.issubset(incoming)
                    or not peer_sync._valid_layout_row(table, incoming)):
                continue
        row = {k: v for k, v in incoming.items() if k in table_cols}
        if table == "quota_grant_leases":
            if row["created_at"] < effective_lease_cutoff_ts and row["updated_at"] < effective_lease_cutoff_ts:
                continue
            if (row["lease_id"] in refunded or row["lease_id"] in incoming_refunds) and row["state"] != "released":
                continue
            if (row["state"] in ("committed", "released") and row["updated_at"] < cutoff_ts
                    and row["created_at"] < cutoff_ts):
                # Before confirmation, a long-offline standby still needs the final
                # decision for its local reservation. Never import expired history.
                if not conn.execute("""SELECT 1 FROM quota_grant_leases
                        WHERE lease_id=? AND state='reserved'""", (row["lease_id"],)).fetchone():
                    continue
        if table in peer_sync._PURGE_CLOCKS:
            purge_ts = gone.get(("member_purge", row.get("discord_id")), -1)
            if max(row[field] for field in peer_sync._PURGE_CLOCKS[table]) <= purge_ts:
                continue
        if table == "quota_grants":
            row.setdefault("expires_at", 0.0)
        values = tuple(row[k] for k in keys)
        if table in ("model_buckets", "quota_grants", "lottery_applications"):
            from ..buckets import is_retired_ai_studio_model
            if is_retired_ai_studio_model(row["id" if table == "model_buckets" else "bucket_id"]):
                if table == "model_buckets":
                    continue
                if table == "quota_grants" and (row["status"] == "active" or row["audit_status"] == "pending"):
                    row.update(status="expired", audit_status="exempt_retired")
                elif table == "lottery_applications" and row["status"] == "pending":
                    row["status"] = "cancelled"
        if table in ("discord_users", "api_keys"):
            did = row.get("discord_id")
            if not (did or "").strip() or gone.get(("discord_user", did), -1) >= row["created_at"]:
                continue
            if table == "api_keys" and (row["owner_type"] != "discord"
                    or ("api_key", row["key_id"]) in gone):
                continue
        if table in ("quota_grants", "lottery_applications"):
            deleted = max(gone.get((kind, row["discord_id"]), -1)
                          for kind in ("discord_user", "member_purge"))
            if table == "quota_grants" and row["status"] == "active" and row["created_at"] <= deleted:
                continue
            if table == "lottery_applications" and row["status"] == "pending" and row["updated_at"] <= deleted:
                continue
        if table == "system_settings" and values[0] in peer_sync._LOCAL_SETTINGS:
            continue
        if table == "ui_layout_prefs" and not peer_sync._accept_layout_version(conn, row):
            continue
        yield row, values


def _incoming_archive(snapshot):
    row = next((r for r in snapshot.get("system_settings", ()) if r.get("key") == _ARCHIVE_KEY), None)
    if not row or not row.get("value"):
        return "", 0.0
    return str(row["value"]), float(row.get("updated_at") or 0.0)


def _merge_tables(peer, conn, snapshot, gone, invalidated, dirty, *, fenced_epoch, effective_cutoff="",
                  from_primary=False, settled_leases=None):
    from .. import peer_sync

    layout_targets = set()
    for table, keys in peer_sync._TABLES.items():
        if table == "quota_grants":
            cutoff_pt = max(_archive_cutoff(conn), effective_cutoff)
        for row, values in _incoming_rows(conn, table, keys, snapshot, gone):
            current = conn.execute(f"SELECT * FROM {table} WHERE {peer_sync._where(keys)} ORDER BY rowid DESC LIMIT 1",
                                   values).fetchone()
            if table == "ui_layout_subjects":
                if not current or peer_sync._subject_rank(row) > peer_sync._subject_rank(dict(current)):
                    peer_sync.save_subject(conn, *values, row["subject_gen"], row["purged"], row["reset_epoch"],
                                           row["origin_node"], row["updated_at"])
                continue
            if table == "ui_layout_prefs":
                if current and peer_sync._layout_rank(row) <= peer_sync._layout_rank(dict(current)):
                    continue
                layout_targets.add(values[:2])
            elif table == "quota_grant_leases":
                if row["state"] not in ("reserved", "committed", "released", "orphaned_locked"):
                    raise ValueError("Invalid peer lease state")
                refund = current and current["state"] == "orphaned_locked" and row["state"] == "released"
                if current and not refund and (current["state"] != "reserved" or row["state"] == "reserved"):
                    continue
                if refund:
                    row = dict(current, state="released", actual_cost=0, cost=0, updated_at=row["updated_at"])
                    # Undo carried credit even for a lease-only delta or a tied grant clock.
                    if current["natural_key"]:
                        locked = peer.store._remaining_orphan_cost(conn, current)
                        peer.store._remove_carried_lock(conn, current, locked, row["updated_at"])
                if row["natural_key"] and (not current or refund or row["state"] == "orphaned_locked"):
                    dirty.add(("quota_grant", row["natural_key"]))
                if settled_leases is not None and row["state"] != "reserved":
                    settled_leases.append((row["lease_id"], {
                        "state": row["state"],
                        "actual_cost": int(row.get("actual_cost") or 0),
                    }))
            elif table == "quota_grants":
                natural = peer_sync._key(row, keys)
                if (current and row.get("grant_gen") == current["grant_gen"]
                        and row["granted_quota"] != current["granted_quota"]
                        and row.get("orphaned_locked_quota", 0) != current["orphaned_locked_quota"]):
                    # A split snapshot may precede or replay the actual lease transition.
                    locked = conn.execute("""SELECT COALESCE(SUM(cost),0) FROM quota_grant_leases
                        WHERE natural_key=? AND state='orphaned_locked'""", (natural,)).fetchone()[0]
                    if locked != row.get("orphaned_locked_quota", 0):
                        row["granted_quota"] = current["granted_quota"]
                archived = from_primary and row["pt_date"] < cutoff_pt
                totals = _archived_grant_updates(row, current) if archived else {}
                if _prepare_grant(row, current, cutoff_pt, authoritative_archive=archived):
                    row.update(totals)
                elif totals:
                    row = totals
                else:
                    continue
                dirty.add(("quota_grant", natural))
            elif table == "discord_pre_blacklist":
                peer._merge_pre_blacklist_locked(conn, row, current, gone)
                continue
            elif table == "admin_passkeys":
                if not _prepare_passkey(row, current, gone):
                    continue
            elif table == "admin_unlock_leases" and current:
                row = _merge_unlock_lease(row, current, fenced_epoch)
                if row is None:
                    continue
            elif table == "system_settings" and values[0] == _ARCHIVE_KEY:
                # Stage the archive watermark until grants, leases, and incoming shards are materialized.
                continue
            elif table == "system_settings" and values[0] == _LEASE_CUTOFF_KEY:
                cutoff = float(row["value"])
                if not math.isfinite(cutoff) or cutoff < 0:
                    raise ValueError("Invalid lease retention cutoff")
                if current and float(current["value"]) >= cutoff:
                    continue
            elif table == "system_settings" and values[0] == "v302_orphan_refund_cutoff_ts":
                # Concurrent first boots must never extend the historical interval.
                if current and float(current["value"]) <= float(row["value"]):
                    continue
            elif table == "system_settings" and values[0] in ("admin_sessions_ver", "admin_totp_last_step"):
                if current and int(current["value"]) >= int(row["value"]):
                    continue
            elif table == "admin_auth_nonces":
                if current or row["expires_at"] <= time.time():
                    continue
            elif table == "lottery_windows":
                if current and _window_rank(row) <= _window_rank(current):
                    continue
            elif table == "lottery_applications":
                if not _accept_application(conn, row, current, values, gone):
                    continue
            elif table in ("penalty_events", "quota_lease_refunds"):
                if current:
                    continue
                if table == "quota_lease_refunds":
                    # The ledger may arrive without the released row (split delta or TTL).
                    lease = conn.execute("""SELECT * FROM quota_grant_leases
                        WHERE lease_id=? AND state IN ('reserved','orphaned_locked')""", values).fetchone()
                    if lease:
                        conn.execute("""UPDATE quota_grant_leases SET state='released',actual_cost=0,cost=0,
                            updated_at=? WHERE lease_id=?""", (row["updated_at"], lease["lease_id"]))
                        if settled_leases is not None:
                            settled_leases.append((lease["lease_id"], {"state": "released", "actual_cost": 0}))
                        if lease["natural_key"]:
                            locked = peer.store._remaining_orphan_cost(conn, lease)
                            peer.store._remove_carried_lock(conn, lease, locked, row["updated_at"])
                            dirty.add(("quota_grant", lease["natural_key"]))
            elif table == "penalty_appeals":
                if current and current["resolved_at"] >= row["resolved_at"]:
                    continue
            else:
                kind = {"api_keys": "api_key", "discord_users": "discord_user",
                        "quota_tiers": "quota_tier", "model_buckets": "model_bucket"}.get(table)
                if kind and gone.get((kind, str(values[0])), -1) >= row["updated_at"]:
                    continue
                if table == "user_standing_ledger" and current:
                    row["ban_count"] = max(current["ban_count"], row["ban_count"])
                    row["permanent_banned"] = max(current["permanent_banned"], row["permanent_banned"])
                    if current["updated_at"] >= row["updated_at"]:
                        conn.execute("""UPDATE user_standing_ledger SET ban_count=?,permanent_banned=?
                            WHERE discord_id=?""", (row["ban_count"], row["permanent_banned"], values[0]))
                if table == "discord_users":
                    # Profile timestamps and session invalidations advance independently.
                    if current:
                        row["session_ver"] = max(current["session_ver"], int(row.get("session_ver", 1)))
                    if not current or row["session_ver"] > current["session_ver"]:
                        invalidated.add(row["discord_id"])
                        if current and current["updated_at"] >= row["updated_at"]:
                            conn.execute("UPDATE discord_users SET session_ver=? WHERE discord_id=?",
                                         (row["session_ver"], row["discord_id"]))
                if current and current["updated_at"] >= row["updated_at"]:
                    continue
                if table == "api_keys":
                    from ..db import compute_key_id
                    if compute_key_id(row["key_value"]) != row["key_id"]:
                        raise ValueError("Peer key ID mismatch")
                    conflict = conn.execute("SELECT key_id FROM api_keys WHERE key_value=?", (row["key_value"],)).fetchone()
                    if conflict and conflict[0] != row["key_id"]:
                        raise ValueError("Peer key conflict")
                    row.pop("total_used", None)
                    dirty.add(("api_key_used", row["key_id"]))
            if current:
                fields = [c for c in row if c not in keys]
                assignments = ",".join(c+"=?" for c in fields)
                conn.execute(f"UPDATE {table} SET {assignments} WHERE {peer_sync._where(keys)}",
                             (*[row[c] for c in fields], *values))
            else:
                conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                             tuple(row.values()))
    return layout_targets


def _prune_layout_and_applications(conn, layout_targets):
    for target in layout_targets:
        conn.execute("""DELETE FROM ui_layout_prefs WHERE rowid IN (
            SELECT rowid FROM ui_layout_prefs WHERE subject_key=? AND surface=?
            ORDER BY subject_gen DESC,reset_epoch DESC,updated_at DESC,revision DESC,page_id DESC,panel_id DESC
            LIMIT -1 OFFSET 128)""", target)
    conn.execute("""DELETE FROM lottery_applications AS a WHERE status NOT IN ('won','lost','disqualified')
        AND EXISTS (SELECT 1 FROM peer_tombstones WHERE entity_type='lottery_app'
            AND entity_key=a.pt_date||':'||a.window_idx||':'||a.discord_id AND deleted_at>=a.updated_at)
        AND NOT EXISTS (SELECT 1 FROM lottery_windows w WHERE w.pt_date=a.pt_date
            AND w.window_idx=a.window_idx AND w.status='settled')""")


def _merge_shards(conn, snapshot, dirty):
    from .. import peer_sync

    cutoff_pt = _archive_cutoff(conn)
    for s in snapshot.get("peer_usage_shards", []):
        kind, natural = s["shard_kind"], s["natural_key"]
        if kind not in peer_sync._COUNTERS or min(s["count_a"], s["count_b"]) < 0:
            raise ValueError("Invalid peer counters")
        if ((kind == "quota_grant" and natural < cutoff_pt)
                or (kind == "daily_usage" and natural.partition("|")[2] < cutoff_pt)):
            continue
        cur = conn.execute("""INSERT INTO peer_usage_shards VALUES (?,?,?,?,?,?)
            ON CONFLICT(origin_node,shard_kind,natural_key) DO UPDATE SET
            count_a=MAX(count_a,excluded.count_a), count_b=MAX(count_b,excluded.count_b),
            updated_at=MAX(updated_at,excluded.updated_at)
            WHERE count_a<excluded.count_a OR count_b<excluded.count_b""",
            (s["origin_node"], kind, natural, s["count_a"], s["count_b"], s["updated_at"]))
        if cur.rowcount:
            dirty.add((kind, natural))
    for s in snapshot.get("peer_grant_call_shards", []):
        natural = s["natural_key"]
        if natural < cutoff_pt:
            continue
        if min(s["v24_calls"], s["v24_cost"]) < 0:
            raise ValueError("Invalid peer grant call counters")
        cur = conn.execute("""INSERT INTO peer_grant_call_shards VALUES (?,?,?,?,?)
            ON CONFLICT(origin_node,natural_key) DO UPDATE SET
            v24_calls=MAX(v24_calls,excluded.v24_calls), v24_cost=MAX(v24_cost,excluded.v24_cost),
            updated_at=MAX(updated_at,excluded.updated_at)
            WHERE v24_calls<excluded.v24_calls OR v24_cost<excluded.v24_cost
               OR updated_at<excluded.updated_at""",
            (s["origin_node"], natural, s["v24_calls"], s["v24_cost"], s["updated_at"]))
        if cur.rowcount:
            dirty.add(("quota_grant", natural))
