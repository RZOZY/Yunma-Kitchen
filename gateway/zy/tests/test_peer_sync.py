"""V3.2 local recovery, settlement and retention of migrated gateway data."""
import asyncio
import time
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import db, discord_auth
from gateway.zy.local_runtime import LocalRuntime
from gateway.zy.tests.matrix_samples import allow_tw_egress, sample_capacity

BUCKET = "pg-gemini-4-carbon"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_NODE_ID", "yunmao-aws-jp")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "local-test-only-portal-secret-1234567890")
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SITE_MAINTENANCE_CLOSED", "0")
    result = db.ZyStore(tmp_path / "gateway/egg_relay.db", data_dir=tmp_path)
    result.set_settings({"public_base_url": "https://charity.example.org"})
    monkeypatch.setattr(db, "_GLOBAL_STORE", result)
    allow_tw_egress(result)
    return result


def reopen(store):
    return db.ZyStore(store.db_path, data_dir=store.peer.root)


def query(store, sql):
    with closing(store._connect()) as conn:
        return [dict(r) for r in conn.execute(sql)]


def reserve(store, count=1):
    sample_capacity(store)
    ids = []
    for index in range(42, 42 + count):
        _, key = store.issue_or_get_discord_key(discord_id=str(index), username=f"member{index}")
        store.grant_direct_ticket(str(index), BUCKET, 1, duration_minutes=60)
        decision = store.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False, _budget=(1, 1))
        assert decision.allowed, decision.message
        ids.append(decision.reservation.lease_id)
    return ids


def _lease_states(store):
    return {r["lease_id"]: r["state"] for r in query(store, "SELECT lease_id,state FROM quota_grant_leases")}


def test_legacy_configuration_cannot_enable_peer_transport(store, monkeypatch):
    monkeypatch.setenv("GATEWAY_PEER_URL", "https://obsolete.example.org")
    monkeypatch.setenv("GATEWAY_PEER_SECRET", "obsolete-test-only-secret")
    monkeypatch.setenv("GATEWAY_PEER_ROLE", "secondary")
    restored = reopen(store)
    monkeypatch.setattr(db, "_GLOBAL_STORE", restored)
    runtime = restored.peer
    assert isinstance(runtime, LocalRuntime)
    assert runtime.mode == "standalone" and not runtime.enabled and not runtime.is_fenced
    assert runtime.is_draw_primary() and runtime.is_auth_primary()
    assert runtime.designated_primary() == "yunmao-aws-jp"
    for method in ("promote", "merge", "snapshot", "authenticate", "lease_rpc", "fetch_remote_telemetry"):
        assert not hasattr(runtime, method)
    assert not any(getattr(route, "path", "").startswith("/__zy/peer/") for route in gw.app.routes)
    client = TestClient(gw.app, base_url="http://127.0.0.1:3001")
    for endpoint in ("status", "changes", "admin-auth-rpc", "reserve-lease", "settle-lease",
                     "promote", "fence-epoch", "mihomo-action"):
        for method in ("GET", "POST"):
            assert client.request(method, "/__zy/peer/" + endpoint).status_code == 404
    assert client.post("/__zy/admin/cluster/primary").status_code == 404


def test_rotation_and_deletion_survive_restart(store):
    _, other = store.issue_or_get_discord_key(discord_id="41", username="other")
    _, key = store.issue_or_get_discord_key(discord_id="42", username="user", access_token="fixture",
                                             refresh_token="refresh-fixture")
    restored = reopen(store)
    assert restored.get_discord_oauth_tokens("42")["refresh_token"] == "refresh-fixture"
    new = restored.rotate_discord_key("42")
    assert store.get_key_by_value(key["key_value"]) is None
    assert store.get_key_by_value(new["key_value"])["discord_id"] == "42"
    assert store.get_key_by_value(other["key_value"])["discord_id"] == "41"
    assert store.kick_delete("42") and store.kick_delete("41")
    restored = reopen(store)
    for did, removed in (("42", new), ("41", other)):
        assert restored.get_discord_user(did) is None
        assert restored.get_key_by_value(removed["key_value"]) is None


def test_session_version_invalidates_trusted_lease_across_restart(store):
    row, _ = store.issue_or_get_discord_key(discord_id="42", username="local")
    store.set_settings({"admin_discord_id": "42", "admin_totp_secret_enc": "configured"})
    sv = row["session_ver"]
    identity = dict(did="42", sv=sv, browser_bind_hash="browser", portal_tok_hash="token")
    lease = store.create_portal_admin_lease(**identity, admin_ver=int(store.get_setting("admin_sessions_ver")),
                                            source="portal_totp", trusted=1)
    assert store.verify_portal_admin(**identity, allow_trusted_browser=True)["lease"] == lease
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE discord_users SET session_ver=session_ver+1 WHERE discord_id='42'")
    restored = reopen(store)
    restored.issue_or_get_discord_key(discord_id="42", username="newer")
    assert restored.get_discord_user("42")["session_ver"] == sv+1
    assert not restored.verify_portal_admin(**identity, allow_trusted_browser=True)
    assert not restored.verify_portal_admin(**dict(identity, sv=sv+1), allow_trusted_browser=True)
    assert not restored.list_active_admin_devices("browser")


def test_permanent_ban_survives_member_deletion(store):
    store.issue_or_get_discord_key(discord_id="44", username="member")
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE user_standing_ledger SET ban_count=2 WHERE discord_id='44'")
    assert not store.get_standing("44")["permanent_banned"]
    store.update_discord_user("44", {"is_banned": True, "ban_reason": "third ban"})
    expires = store.get_discord_user("44")["ban_expires_at"]
    store.tick_lottery_and_audits(now=expires + 1)
    restored = reopen(store)
    assert restored.get_discord_user("44") is None
    standing = restored.get_standing("44")
    assert standing["ban_count"] == 3 and standing["permanent_banned"] == 1


def test_three_calls_four_tickets_and_no_duplicate_usage_on_restart(store):
    _, key = store.issue_or_get_discord_key(discord_id="42", username="member")
    sample_capacity(store)
    store.grant_direct_ticket("42", BUCKET, 4)
    for budget, tokens, cost in [((1, 1), 1, 1), ((1, 1), 1, 1), ((60001, 0), 80001, 2)]:
        decision = store.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False, _budget=budget)
        assert decision.allowed and decision.reservation.ticket_cost == cost
        store.commit_quota_slot(decision.reservation, total_tokens=tokens)
    for _ in range(2):
        store = reopen(store)
        assert store.get_key_by_value(key["key_value"])["total_used"] == 3
        assert query(store, "SELECT success_count FROM daily_usage") == [{"success_count": 3}] * 2
        assert query(store, "SELECT used_valid,calls_valid,status FROM quota_grants") == [
            dict(used_valid=4, calls_valid=3, status="exhausted")]


def test_manual_reissue_preserves_totals_and_rejects_stale_release(store):
    lid, = reserve(store)
    store.settle_lease(lid, "committed")
    old, = query(store, "SELECT * FROM quota_grants")
    assert old["status"] == "exhausted"
    store.grant_direct_ticket("42", BUCKET, 5)
    with pytest.raises(ValueError):
        store.release_active_grant("42", grant_id=old["id"], grant_gen=old["grant_gen"])
    assert query(reopen(store), """SELECT grant_gen,status,granted_quota,gen_used_offset,used_valid,calls_valid,
                       junk_strikes,orphaned_locked_quota FROM quota_grants""") == [
        dict(grant_gen=2, status="active", granted_quota=6, gen_used_offset=1,
             used_valid=1, calls_valid=1, junk_strikes=0, orphaned_locked_quota=0)]


def test_boot_releases_prior_reservation_without_usage(store):
    runtime = store.peer
    runtime.start_boot()
    try:
        seq = runtime.node_boot_seq
        lid, = reserve(store)
        assert _lease_states(store) == {lid: "reserved"}
        with pytest.raises(OSError):
            reopen(store).peer.start_boot()
    finally:
        runtime.close_boot()
    runtime.start_boot()
    try:
        assert runtime.node_boot_seq == seq + 1
        assert not store._live_reservations and not store._inflight_grants_by_gen
        assert store.settle_lease(lid, "committed") == dict(state="released", actual_cost=0)
        assert not query(store, "SELECT * FROM upstream_attempt_events")
        assert query(store, "SELECT state,cost,actual_cost FROM quota_grant_leases") == [
            dict(state="released", cost=0, actual_cost=0)]
        assert query(store, "SELECT used_valid,calls_valid,orphaned_locked_quota,status FROM quota_grants") == [
            dict(used_valid=0, calls_valid=0, orphaned_locked_quota=0, status="active")]
    finally:
        runtime.close_boot()


def test_orphan_refund_restores_in_place_once(store):
    lid, = reserve(store)
    store.settle_lease(lid, "orphaned_locked")
    assert _lease_states(store) == {lid: "orphaned_locked"}
    assert query(store, "SELECT status FROM quota_grants") == [{"status": "exhausted"}]
    asyncio.run(store.peer.tick())
    entry, = query(store, "SELECT * FROM quota_lease_refunds")
    assert (entry["resolution"], entry["refunded_cost"], entry["comp_natural_key"]) == ("restored_in_place", 1, "")
    released, = query(store, "SELECT * FROM quota_grant_leases")
    assert (released["state"], released["cost"], released["actual_cost"]) == ("released", 0, 0)
    restored = reopen(store)
    assert restored.refund_orphaned_locked_leases() == 0
    assert query(restored, "SELECT status,orphaned_locked_quota,granted_quota FROM quota_grants") == [
        dict(status="active", orphaned_locked_quota=0, granted_quota=1)]
    assert _lease_states(restored) == {lid: "released"}
    assert query(restored, "SELECT * FROM quota_lease_refunds") == [entry]


def test_orphan_refund_cutoff_guards_and_restart(store):
    first, admin, later = reserve(store, 3)
    for lid in (first, admin, later):
        store.settle_lease(lid, "orphaned_locked")
    ts = time.time()
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET created_at=? WHERE lease_id=?", (ts, first))
        conn.execute("UPDATE quota_grant_leases SET created_at=? WHERE lease_id=?", (ts+1, later))
        conn.execute("UPDATE quota_grant_leases SET is_admin_lease=1 WHERE lease_id=?", (admin,))
        conn.execute("""CREATE TRIGGER skip_release BEFORE UPDATE ON quota_grant_leases
            WHEN NEW.state='released' BEGIN SELECT RAISE(IGNORE); END""")
    assert store.refund_orphaned_locked_leases(now=ts) == 0
    assert not query(store, "SELECT * FROM quota_lease_refunds")
    with closing(store._connect()) as conn, conn:
        conn.execute("DROP TRIGGER skip_release")
        conn.execute("UPDATE quota_grants SET expires_at=? WHERE discord_id='42'", (ts,))
    assert store.refund_orphaned_locked_leases(now=ts+2) == 1
    assert store.refund_orphaned_locked_leases(now=ts+3) == 0
    restored = reopen(store)
    assert restored.refund_orphaned_locked_leases(now=ts+4) == 0
    assert float(restored.get_setting("v302_orphan_refund_cutoff_ts")) == ts
    assert _lease_states(restored) == {first: "released", admin: "orphaned_locked", later: "orphaned_locked"}
    entry, = query(restored, "SELECT * FROM quota_lease_refunds")
    comp, = query(restored, "SELECT * FROM quota_grants WHERE window_idx<0")
    assert entry["lease_id"] == first and entry["comp_natural_key"] == restored.grant_key(comp)
    # Even with a stale lease on disk, the refund ledger prevents a second credit.
    with closing(restored._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET state='orphaned_locked',cost=1 WHERE lease_id=?", (first,))
    assert restored.refund_orphaned_locked_leases(now=ts+5) == 0
    assert query(restored, "SELECT * FROM quota_grants WHERE window_idx<0") == [comp]


def test_orphan_refund_collision_and_ineligible_members(store):
    ids = reserve(store, 4)
    for lid in ids:
        store.settle_lease(lid, "orphaned_locked")
    ts = time.time()
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET status='returned'")
        conn.execute("UPDATE discord_users SET is_banned=1 WHERE discord_id='43'")
        conn.execute("DELETE FROM discord_users WHERE discord_id='44'")
        conn.execute("INSERT INTO discord_pre_blacklist(entry_uid,discord_id) VALUES('blocked','45')")
        idx = store._compensation_window(conn, ids[0], db.pt_date_key(ts), "42", BUCKET)
    store.grant_direct_ticket("42", BUCKET, 3, window_idx=idx, now=ts, duration_minutes=60)
    assert store.refund_orphaned_locked_leases(now=ts) == 4
    grants = query(store, "SELECT * FROM quota_grants WHERE window_idx<0 ORDER BY id")
    assert [(r["window_idx"], r["granted_quota"], r["discord_id"]) for r in grants] == [
        (idx, 3, "42"), (idx-1, 1, "42")]
    assert len(query(store, "SELECT * FROM quota_lease_refunds WHERE resolution='ineligible'")) == 3


def test_start_boot_releases_lock_on_recovery_failure(store, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("recovery failed")

    with monkeypatch.context() as patch:
        patch.setattr(store, "freeze_prior_boot", fail)
        with pytest.raises(RuntimeError, match="recovery failed"):
            store.peer.start_boot()
    store.peer.start_boot()
    store.peer.close_boot()


def test_retry_visits_entire_queue_after_timeout(store, monkeypatch):
    attempts = []

    async def deliver(payload):
        attempts.append(payload["lease_id"])
        if len(attempts) == 1:
            raise TimeoutError

    monkeypatch.setattr(store.peer._leases, "_deliver", deliver)
    with closing(store._connect()) as conn, conn:
        conn.executemany("INSERT INTO pending_settlements VALUES(?,json_object('lease_id',?))",
                         [(str(i), str(i)) for i in range(52)])
    asyncio.run(store.peer.retry_settlements())
    assert len(attempts) == 52 and set(attempts) == store.peer.pending_lease_ids()


def test_start_boot_preserves_all_pending_sources_and_retries_past_failures(store):
    database, sidecar, memory, stale = reserve(store, 4)
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET origin_node='previous',origin_boot_seq=99,write_epoch=9")
    runtime = store.peer
    runtime._enqueue(dict(lease_id="missing", state="committed"))
    runtime._enqueue(dict(lease_id=database, state="committed"))
    runtime._save_sidecar(dict(lease_id=sidecar, state="committed"))
    runtime.retain_unsettled(dict(lease_id=memory, state="committed"))
    runtime.start_boot()
    try:
        assert _lease_states(store) == {database: "reserved", sidecar: "reserved", memory: "reserved", stale: "released"}
        for _ in range(2):
            asyncio.run(runtime.retry_settlements())
            assert _lease_states(store) == {database: "committed", sidecar: "committed",
                                            memory: "committed", stale: "released"}
            assert runtime.pending_lease_ids() == {"missing"}
            assert query(store, "SELECT SUM(used_valid) used, SUM(calls_valid) calls FROM quota_grants") == [
                dict(used=3, calls=3)]
    finally:
        runtime.close_boot()


def test_finish_request_clears_inflight_before_portal_release(store):
    _, key = store.issue_or_get_discord_key(discord_id="55", username="member")
    sample_capacity(store)
    grant = store.grant_direct_ticket("55", BUCKET, 1, duration_minutes=60)
    dec = asyncio.run(store.peer.reserve_request(key["key_value"], BUCKET))
    assert dec.allowed and dec.reservation is not None
    res = dec.reservation
    assert res.lease_id in store._live_reservations
    assert sum(store._inflight_grants_by_gen.values()) == 1
    origin = "https://charity.example.org"
    client = TestClient(gw.app, base_url=origin, headers={"Origin": origin})
    client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session("55"))
    url = "/api/portal/lottery/release"
    target = dict(grant_id=grant["id"], grant_gen=res.grant_gen)
    assert client.post(url, json=target).status_code == 400
    asyncio.run(store.peer.finish_request(res, False))
    assert res.released and res.lease_id not in store._live_reservations
    assert not store._inflight_grants_by_gen
    retry = store.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False)
    assert retry.allowed, retry.message
    store.release_quota_slot(retry.reservation)
    assert not store.has_grant_inflight(grant["id"])
    assert client.post(url, json={"grant_id": grant["id"]}).status_code == 400
    returned = client.post(url, json=target).json()
    assert returned["ok"] and returned["returned"] == 1


def test_archive_watermark_preserves_totals_and_pt_boundary_on_restart(store):
    # This UTC day is still the previous day in PT.
    cutoff_ts = datetime(2026, 1, 2, 3, tzinfo=timezone.utc).timestamp()
    now = cutoff_ts + 30 * 86400
    old, boundary = db.pt_date_key(cutoff_ts - 86400), db.pt_date_key(cutoff_ts)
    _, key = store.issue_or_get_discord_key(discord_id="42", username="member")
    natural = f"{old}|1|42|{BUCKET}"
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status)
            VALUES (?,1,'42',?,8,'expired')""", (old, BUCKET))
        # Migrated counters can be newer than the grant summary.
        conn.execute("INSERT INTO peer_usage_shards VALUES ('old','quota_grant',?,4,2,1)", (natural,))
        conn.execute("INSERT INTO peer_grant_call_shards VALUES ('old',?,3,4,1)", (natural,))
        conn.execute("INSERT INTO peer_usage_shards VALUES ('old','api_key_used',?,4,0,1)", (key["key_id"],))
        for day in (old, boundary):
            conn.execute("INSERT INTO daily_usage VALUES ('42',?,?,4,0,1)", (day, BUCKET))
            conn.execute("INSERT INTO peer_usage_shards VALUES ('old','daily_usage',?,4,0,1)",
                         (f"42|{day}|{BUCKET}",))
    store.peer.prune_terminal_tables(now)
    restored = reopen(store)
    restored.peer.prune_terminal_tables(now - 86400)
    for node in (store, restored):
        assert node.get_setting("shard_archive_cutoff_pt") == boundary
        assert query(node, "SELECT pt_date FROM daily_usage") == [dict(pt_date=boundary)]
        assert query(node, "SELECT used_valid,calls_valid,junk_strikes FROM quota_grants") == [
            dict(used_valid=4, calls_valid=3, junk_strikes=2)]
        assert not query(node, "SELECT * FROM peer_grant_call_shards")
        assert query(node, "SELECT shard_kind,natural_key,count_a FROM peer_usage_shards ORDER BY shard_kind") == [
            dict(shard_kind="api_key_used", natural_key=key["key_id"], count_a=4),
            dict(shard_kind="daily_usage", natural_key=f"42|{boundary}|{BUCKET}", count_a=4)]


@pytest.mark.parametrize("used,expected_calls", [(1, 2), (3, 3)])
def test_archive_clamps_call_cost_per_legacy_origin(store, used, expected_calls):
    with closing(store._connect()) as conn, conn:
        conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status)
            VALUES ('2020-01-01',1,'42',?,8,'expired')""", (BUCKET,))
        natural = f"2020-01-01|1|42|{BUCKET}"
        conn.executemany("INSERT INTO peer_usage_shards VALUES (?,'quota_grant',?,?,?,1)",
                         [("first", natural, used, 0), ("second", natural, 1, 1)])
        conn.execute("INSERT INTO peer_grant_call_shards VALUES ('first',?,1,2,1)", (natural,))
    store.peer.prune_terminal_tables()
    assert query(store, "SELECT used_valid,calls_valid,junk_strikes FROM quota_grants") == [
        dict(used_valid=used+1, calls_valid=expected_calls, junk_strikes=1)]


def test_archive_waits_for_inactive_grant_and_no_reservation(store):
    reserved, other = reserve(store, 2)
    store.settle_lease(other, "released")
    now = time.time() + 32 * 86400
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET status='expired' WHERE discord_id='42'")
        for grant in conn.execute("SELECT * FROM quota_grants"):
            conn.execute("INSERT INTO peer_usage_shards VALUES ('node-sg','quota_grant',?,1,0,1)",
                         (store.grant_key(grant),))
            conn.execute("INSERT INTO peer_grant_call_shards VALUES ('node-sg',?,1,1,1)", (store.grant_key(grant),))
    store.peer.prune_terminal_tables(now)
    assert len(query(store, "SELECT * FROM peer_usage_shards WHERE shard_kind='quota_grant'")) == 2
    assert len(query(store, "SELECT * FROM peer_grant_call_shards")) == 2
    # Archiving summary counters never deletes lease history.
    assert _lease_states(store) == {reserved: "reserved", other: "released"}
    with closing(store._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET state='released'")
        conn.execute("UPDATE quota_grants SET status='expired'")
    store.peer.prune_terminal_tables(now)
    assert not query(store, "SELECT * FROM peer_usage_shards WHERE shard_kind='quota_grant'")
    assert not query(store, "SELECT * FROM peer_grant_call_shards")
    assert query(store, "SELECT used_valid FROM quota_grants") == [dict(used_valid=1)] * 2


def test_pruning_preserves_lease_ledger_and_prevents_double_charge(store):
    paid, released, pending, locked = reserve(store, 4)
    store.settle_lease(paid, "committed")
    store.settle_lease(released, "released")
    store.settle_lease(locked, "orphaned_locked")
    store.peer._enqueue(dict(lease_id=pending, state="committed"))
    now = time.time() + 32 * 86400
    store.peer.prune_terminal_tables(now)
    restored = reopen(store)
    restored.peer.prune_terminal_tables(now - 3 * 86400)
    assert _lease_states(restored) == {paid: "committed", released: "released",
                                       pending: "reserved", locked: "orphaned_locked"}
    assert restored.peer.pending_lease_ids() == {pending}
    assert restored.settle_lease(paid, "committed") == dict(state="committed", actual_cost=1)
    assert restored.settle_lease(released, "committed") == dict(state="released", actual_cost=0)
    assert query(restored, "SELECT SUM(total_used) used FROM api_keys") == [dict(used=1)]
    assert query(restored, "SELECT SUM(used_valid) used,SUM(calls_valid) calls FROM quota_grants") == [
        dict(used=1, calls=1)]
    asyncio.run(restored.peer.retry_settlements())
    assert _lease_states(restored)[pending] == "committed"
    assert query(restored, "SELECT SUM(total_used) used FROM api_keys") == [dict(used=2)]


def test_refund_ledger_prevents_duplicate_credit_after_terminal_row_loss(store):
    lid, = reserve(store)
    store.settle_lease(lid, "orphaned_locked")
    assert store.refund_orphaned_locked_leases() == 1
    ledger = query(store, "SELECT * FROM quota_lease_refunds")
    assert len(ledger) == 1
    with closing(store._connect()) as conn, conn:
        conn.execute("DELETE FROM quota_grant_leases WHERE lease_id=?", (lid,))
    restored = reopen(store)
    assert restored.refund_orphaned_locked_leases() == 0
    with pytest.raises(ValueError, match="Unknown lease"):
        restored.settle_lease(lid, "orphaned_locked")
    assert not _lease_states(restored)
    assert query(restored, "SELECT orphaned_locked_quota,status FROM quota_grants") == [
        dict(orphaned_locked_quota=0, status="active")]
    assert query(restored, "SELECT * FROM quota_lease_refunds") == ledger


def test_local_tick_settles_last_application_once(store, monkeypatch):
    end = datetime(2026, 2, 2, 1, 30, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(time, "time", lambda: end)
    allow_tw_egress(store)
    store.set_settings({"lottery_window_times_bjt": "09:00,12:00", "lottery_window_minutes": 30})
    store.issue_or_get_discord_key(discord_id="9", username="lottery")
    store.tick_lottery_and_audits(now=end-60)
    sample_capacity(store, end-60)
    store.submit_or_update_lottery_application("9", BUCKET, 10, now=end-60)
    assert not query(store, "SELECT * FROM quota_grants")
    refresh = AsyncMock(side_effect=lambda: sample_capacity(store, end))
    monkeypatch.setattr(store, "refresh_draw_snapshot", refresh)
    assert asyncio.run(store.peer.tick(now=end))["settled_windows"]
    refresh.assert_awaited_once()
    assert query(store, "SELECT status FROM lottery_applications") == [{"status": "won"}]
    assert not reopen(store).tick_lottery_and_audits(now=end+70)["settled_windows"]
    assert query(store, "SELECT granted_quota FROM quota_grants") == [{"granted_quota": 10}]


def test_key_and_portal_lookup_are_local(store):
    _, key = store.issue_or_get_discord_key(discord_id="16", username="key-miss")
    found, _ = asyncio.run(gw._verify_any_key(key["key_value"]))
    assert found["key_id"] == key["key_id"]
    missing, _ = asyncio.run(gw._verify_any_key("sk-not-a-key"))
    assert not missing
    store.issue_or_get_discord_key(discord_id="17", username="portal")
    client = TestClient(gw.app, base_url="https://charity.example.org")
    client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session("17"))
    assert client.get("/api/portal/records").status_code == 200


def test_oauth_state_replay_rejected(store, monkeypatch):
    monkeypatch.setattr(discord_auth, "_OAUTH_NONCES", {})
    state = discord_auth.issue_oauth_state(return_to="/portal#tickets")
    assert discord_auth.consume_oauth_state(state) == (True, "/portal#tickets")
    assert not discord_auth.consume_oauth_state(state)[0]
