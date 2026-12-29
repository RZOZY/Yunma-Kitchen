"""Exercise two independent stores through actual signed ASGI requests, without network access."""
import asyncio
import time
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import FastAPI

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw
from gateway.zy import db, discord_auth, peer_sync

SECRET = "test-only-peer-transport-secret"
BUCKET = "pg-gemini-4-carbon"
PATH = "/__zy/peer/status"


def app_for(store):
    app = FastAPI()
    peer_sync.register_peer_routes(app, lambda: store)
    return app


@pytest.fixture
def nodes(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_DEFAULT_PRIMARY", "node-sg")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "shared-test-only-portal-secret-1234567890")
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    result = []
    for node, role, other in (("node-sg", "primary", "hk"), ("node-hk", "secondary", "sg")):
        root = tmp_path / node
        cfg = peer_sync.PeerConfig(node, role, f"https://peer-{other}.charity.example.org", SECRET)
        result.append(db.ZyStore(root / "gateway/egg_relay.db", peer_config=cfg, data_dir=root))
    a, b = result
    for local, remote in ((a, b), (b, a)):
        sample_capacity(local)
        local.peer.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(remote)),
                                             base_url=local.peer.config.url, trust_env=False)
    yield a, b
    for store in result:
        asyncio.run(store.peer.client.aclose())


def query(store, sql):
    with closing(store._connect()) as conn:
        return [dict(r) for r in conn.execute(sql)]


def pull(store):
    assert asyncio.run(store.peer.pull()), store.peer.status()


def test_retired_vps_tombstone_precedes_same_snapshot_and_stale_replays(nodes):
    sender, receiver = nodes
    now = time.time()
    # Simulate a receiver that has not yet learned the retirement.
    with closing(receiver._connect()) as conn, conn:
        conn.execute("DELETE FROM peer_tombstones WHERE entity_type='retired_vps_node'")
    receiver.record_vps_metrics_sample("azure-hk", {"cpu_percent": 99}, now=now)
    stale, = query(receiver, "SELECT * FROM vps_metrics_history")
    receiver.peer._cache_telemetry("azure-hk", {"node_id": "azure-hk", "captured_at": now})
    assert receiver.peer.remote_telemetry
    sender.record_vps_metrics_sample("altare-sg", {"cpu_percent": 33}, now=now)
    with closing(sender._connect()) as conn, conn:
        conn.execute("UPDATE peer_tombstones SET deleted_at=? WHERE entity_type='retired_vps_node'",
                     (now - 40 * 86400,))
    receiver.peer._confirmed_through = now
    snapshot = sender.peer.snapshot()
    assert all(row["key"] != "v304_purged_azure_hk" for row in snapshot["system_settings"])
    snapshot["vps_metrics_history"].append(dict(stale, ts=stale["ts"]+60, updated_at=now+60))
    receiver.peer.merge(snapshot)
    assert not receiver.peer.remote_telemetry and not receiver.peer.last_peer_node_id
    assert query(receiver, "SELECT node_id FROM vps_metrics_history") == [{"node_id": "altare-sg"}]
    retired, = receiver.peer.snapshot(since=now+1)["peer_tombstones"]
    assert (retired["entity_type"], retired["entity_key"], retired["origin_node"]) == (
        "retired_vps_node", "azure-hk", sender.peer.config.node_id)
    receiver.peer.merge({"vps_metrics_history": [stale]})
    receiver.record_vps_metrics_sample("azure-hk", {}, now=now+120)
    assert not query(receiver, "SELECT 1 FROM vps_metrics_history WHERE node_id='azure-hk'")


def test_signed_pull_and_status_cannot_restore_retired_telemetry(nodes):
    local, remote = nodes
    pull(local)
    node = remote.peer.config.node_id
    assert local.peer.remote_telemetry["node_id"] == node
    with closing(remote._connect()) as conn, conn:
        remote.peer.tombstone(conn, "retired_vps_node", node, time.time())
    pull(local)
    assert not local.peer.remote_telemetry and not local.peer.last_peer_node_id
    assert asyncio.run(local.peer.fetch_remote_telemetry()) == {}
    assert not local.peer.remote_telemetry and not local.peer.last_peer_node_id


def test_signatures_and_replay(nodes):
    a, b = nodes
    async def run():
        client = b.peer.client
        good = peer_sync.signed_headers(b.peer.config, PATH)
        for headers in ({}, {**good, "X-Egg-Peer-Sig": "0"*64},
                        peer_sync.signed_headers(b.peer.config, PATH, now=time.time()-61),
                        peer_sync.signed_headers(b.peer.config, PATH+"?extra=true")):
            resp = await client.get(PATH, headers=headers)
            assert resp.status_code == 404 and resp.json() == {"error": "not found"}
        resp = await client.get(PATH, headers=good)
        assert resp.json()["node_id"] == a.peer.config.node_id and SECRET not in resp.text
        assert (await client.get(PATH, headers=good)).status_code == 404
        assert (await client.get(PATH, headers={**good, "X-Egg-Peer-Node": "renamed"})).status_code == 404
    asyncio.run(run())


def test_disabled_and_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("GATEWAY_PEER_SECRET", "")
    store = db.ZyStore(tmp_path/"disabled.db", data_dir=tmp_path)
    store.peer.start()
    assert not store.peer.enabled and store.peer._task is None
    with pytest.raises(ValueError):
        peer_sync.PeerConfig("one", "primary", "https://peer.example.org", "short")
    with pytest.raises(ValueError):
        peer_sync.PeerConfig("one", "primary", "http://peer.example.org", SECRET)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(store)),
                                     base_url="https://peer.example.org") as client:
            assert (await client.get(PATH)).status_code == 404
    asyncio.run(run())


def test_bidirectional_identity_and_deletion(nodes):
    a, b = nodes
    _, other = b.issue_or_get_discord_key(discord_id="41", username="other")
    a.set_settings({"site_title": "primary title", "tunnel_token": "local-a", "tunnel_mode": "named"})
    b.set_settings({"tunnel_token": "local-b", "tunnel_mode": "quick"})
    _, key = a.issue_or_get_discord_key(discord_id="42", username="user", access_token="fixture",
                                        refresh_token="refresh-fixture")
    pull(b)
    assert b.get_setting("site_title") == "primary title"
    assert b.get_setting("tunnel_token") == "local-b" and b.get_setting("tunnel_mode") == "quick"
    assert b.get_discord_oauth_tokens("42")["refresh_token"] == "refresh-fixture"
    assert b.get_key_by_value(key["key_value"])["id"] != key["id"]
    b.set_settings({"site_title": "secondary title"})
    new = b.rotate_discord_key("42")
    pull(a)
    assert a.get_setting("site_title") == "secondary title"
    assert a.get_setting("tunnel_token") == "local-a"
    assert a.get_key_by_value(key["key_value"]) is None
    assert a.get_key_by_value(new["key_value"])["discord_id"] == "42"
    assert a.get_key_by_value(other["key_value"])["discord_id"] == "41"
    assert a.kick_delete("42")
    assert b.kick_delete("41")
    pull(b)
    pull(a)
    for node in (a, b):
        tombstones = {(r["entity_type"], r["entity_key"]) for r in
                      query(node, "SELECT entity_type, entity_key FROM peer_tombstones")}
        for did, removed in (("42", new), ("41", other)):
            assert node.get_discord_user(did) is None
            assert node.get_key_by_value(removed["key_value"]) is None
            assert ("discord_user", did) in tombstones
            assert ("api_key", removed["key_id"]) in tombstones


def test_peer_session_version_outlives_newer_profile_and_trusted_lease(nodes):
    a, b = nodes
    a.issue_or_get_discord_key(discord_id="42", username="local")
    a.set_settings({"admin_discord_id": "42", "admin_totp_secret_enc": "configured"})
    pull(b)
    row, = b.peer.snapshot()["discord_users"]
    sv = row["session_ver"]
    identity = dict(did="42", sv=sv, browser_bind_hash="browser", portal_tok_hash="token")
    lease = a.create_portal_admin_lease(**identity, admin_ver=int(a.get_setting("admin_sessions_ver")),
                                        source="portal_totp", trusted=1)
    assert a.verify_portal_admin(**identity, allow_trusted_browser=True)["lease"] == lease
    for offset, version, name in [(-1, sv+1, "older"), (1, sv, "newer")]:
        incoming = dict(row, username=name, updated_at=row["updated_at"] + offset, session_ver=version)
        a.peer.merge({"node_id": b.peer.config.node_id, "discord_users": [incoming]})
        user = a.get_discord_user("42")
        assert user["username"] == ("local" if offset < 0 else "newer")
        assert user["session_ver"] == sv+1
        assert not a.verify_portal_admin(**identity, allow_trusted_browser=True)
        assert not a.verify_portal_admin(**dict(identity, sv=sv+1), allow_trusted_browser=True)
        assert not a.list_active_admin_devices("browser")


def test_permanent_ban_survives_cross_node_deletion(nodes):
    a, b = nodes
    a.issue_or_get_discord_key(discord_id="44", username="member")
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE user_standing_ledger SET ban_count=2 WHERE discord_id='44'")
    pull(b)
    assert b.get_standing("44")["ban_count"] == 2
    assert not b.get_standing("44")["permanent_banned"]

    b.update_discord_user("44", {"is_banned": True, "ban_reason": "third ban"})
    expires = b.get_discord_user("44")["ban_expires_at"]
    b.tick_lottery_and_audits(now=expires + 1)
    pull(a)
    for node in (a, b):
        assert node.get_discord_user("44") is None
        standing = node.get_standing("44")
        assert standing["ban_count"] == 3
        assert standing["permanent_banned"] == 1


def consume(store, key, count):
    for _ in range(count):
        decision = store.acquire_quota_slot(key, BUCKET, check_rpm=False)
        assert decision.allowed, decision.message
        store.commit_quota_slot(decision.reservation)


def test_fence_epoch_hands_off_unreplicated_reservation(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    a.grant_direct_ticket("42", BUCKET, 5)
    # Model a reservation made while the standby was offline.
    res = a.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False).reservation
    assert not query(b, "SELECT * FROM quota_grant_leases")
    asyncio.run(b.peer.promote())
    assert a.peer.is_fenced and b.peer.is_draw_primary()
    assert b.peer.current_write_epoch == res.write_epoch + 1
    lease, = query(b, "SELECT * FROM quota_grant_leases")
    assert lease["lease_id"] == res.lease_id and lease["state"] == "reserved"
    assert lease["write_epoch"] == res.write_epoch
    with pytest.raises(PermissionError, match="not_primary"):
        a.settle_lease(res.lease_id, "committed")
    asyncio.run(a.peer.finish_request(res, True))
    assert res.committed
    assert b.settle_lease(res.lease_id, "committed") == {"state": "committed", "actual_cost": 1}
    pull(a)
    for node in nodes:
        for state in ("reserved", "released", "orphaned_locked"):
            node.peer.merge({"quota_grant_leases": [dict(lease, state=state, updated_at=time.time()+100)]})
        assert query(node, "SELECT state FROM quota_grant_leases") == [{"state": "committed"}]
        assert query(node, "SELECT used_valid,calls_valid FROM quota_grants") == [
            {"used_valid": 1, "calls_valid": 1}]


def test_call_shards_three_calls_four_tickets(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    a.grant_direct_ticket("42", BUCKET, 4)
    pull(b)
    consume(a, key["key_value"], 1)
    consume(b, key["key_value"], 1)
    large = a.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False, _budget=(60001, 0))
    assert large.allowed and large.reservation.ticket_cost == 2
    a.commit_quota_slot(large.reservation, total_tokens=80001)
    snapshot = a.peer.snapshot()
    shard, = snapshot.pop("peer_grant_call_shards")
    assert (shard["v24_calls"], shard["v24_cost"]) == (2, 3)
    assert a.peer.snapshot(shard["updated_at"])["peer_grant_call_shards"] == [shard]
    assert not a.peer.snapshot(shard["updated_at"] + 1)["peer_grant_call_shards"]
    # Until the call shard arrives, legacy usage counts once per ticket.
    b.peer.merge(snapshot)
    assert query(b, "SELECT calls_valid FROM quota_grants") == [{"calls_valid": 4}]
    b.peer.merge({"peer_grant_call_shards": [shard]})
    assert query(b, "SELECT calls_valid FROM quota_grants") == [{"calls_valid": 3}]
    stale = dict(shard, v24_calls=1, v24_cost=1, updated_at=shard["updated_at"]+1)
    b.peer.merge({"peer_grant_call_shards": [stale, shard]})
    assert query(b, "SELECT * FROM peer_grant_call_shards WHERE origin_node='node-sg'") == [
        dict(shard, updated_at=stale["updated_at"])]
    pull(a)
    pull(b)
    for node in nodes:
        assert query(node, "SELECT used_valid,calls_valid,status FROM quota_grants") == [
            {"used_valid": 4, "calls_valid": 3, "status": "exhausted"}]


def test_call_cost_clamps_per_origin_before_summing_legacy_usage(nodes):
    a, b = nodes
    a.issue_or_get_discord_key(discord_id="42", username="member")
    grant = a.grant_direct_ticket("42", BUCKET, 8)
    pull(b)
    natural = a.grant_key(grant)
    # The call shard is ahead of its usage shard. It must not cancel the other node's legacy call.
    usage = dict(shard_kind="quota_grant", natural_key=natural, count_a=1, count_b=0, updated_at=1)
    b.peer.merge({
        "peer_usage_shards": [dict(usage, origin_node="node-sg"), dict(usage, origin_node="node-hk", count_b=1)],
        "peer_grant_call_shards": [dict(origin_node="node-sg", natural_key=natural,
                                        v24_calls=1, v24_cost=2, updated_at=2)],
    })
    assert query(b, "SELECT used_valid,calls_valid,junk_strikes FROM quota_grants") == [
        dict(used_valid=2, calls_valid=2, junk_strikes=1)]
    b.peer.merge({"peer_usage_shards": [dict(usage, origin_node="node-sg", count_a=3, updated_at=3)]})
    assert query(b, "SELECT used_valid,calls_valid,junk_strikes FROM quota_grants") == [
        dict(used_valid=4, calls_valid=3, junk_strikes=1)]


def test_manual_reissue_beats_newer_old_generation_and_preserves_totals(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    a.grant_direct_ticket("42", BUCKET, 1)
    consume(a, key["key_value"], 1)
    pull(b)
    old, = query(b, "SELECT * FROM quota_grants")
    assert old["status"] == "exhausted"
    a.grant_direct_ticket("42", BUCKET, 5)
    new, = a.peer.snapshot()["quota_grants"]
    # Simulate clock skew and stale cached totals in the reissue.
    new.update(updated_at=old["updated_at"]-1, used_valid=99, calls_valid=99,
               junk_strikes=99, orphaned_locked_quota=99)
    b.peer.merge({"quota_grants": [new]})
    b.peer.merge({"quota_grants": [dict(old, status="revoked_admin", updated_at=time.time()+100)]})
    assert query(b, """SELECT grant_gen,status,granted_quota,gen_used_offset,used_valid,calls_valid,
                       junk_strikes,orphaned_locked_quota FROM quota_grants""") == [
        dict(grant_gen=2, status="active", granted_quota=6, gen_used_offset=1,
             used_valid=1, calls_valid=1, junk_strikes=0, orphaned_locked_quota=0)]


def test_same_generation_status_rank_and_upstream_exemption(nodes):
    a, b = nodes
    a.issue_or_get_discord_key(discord_id="42", username="member")
    a.grant_direct_ticket("42", BUCKET, 5, window_idx=1)
    pull(b)
    grant, = query(a, "SELECT * FROM quota_grants")
    ts = grant["updated_at"]
    expired = dict(grant, status="expired_upstream_exhausted",
                   audit_status="exempt_upstream_exhausted", updated_at=ts-1)
    b.peer.merge({"quota_grants": [expired, dict(grant, updated_at=ts+100)]})
    assert query(b, "SELECT status FROM quota_grants") == [{"status": "expired_upstream_exhausted"}]
    for offset, audit in enumerate(("pending", "audited"), 1):
        b.peer.merge({"quota_grants": [dict(expired, audit_status=audit, updated_at=ts+offset)]})
        assert query(b, "SELECT audit_status,updated_at FROM quota_grants") == [
            {"audit_status": "exempt_upstream_exhausted", "updated_at": ts+offset}]


def test_boot_broadcast_freezes_prior_reservation_without_usage(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    a.grant_direct_ticket("42", BUCKET, 1)
    pull(b)
    b.peer.start_boot()
    try:
        origin = (b.peer.config.node_id, b.peer.node_boot_seq)
        res = a.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False, _origin=origin).reservation
        asyncio.run(a.peer._replicate(res))
        pull(a)
        assert query(a, "SELECT state FROM quota_grant_leases") == [{"state": "reserved"}]
        b.peer.close_boot()
        b.peer.start_boot()
        assert b.peer.snapshot()["node_boot_seq"] == origin[1]+1
        pull(a)
        pull(a)
    finally:
        b.peer.close_boot()
    assert not query(a, "SELECT * FROM upstream_attempt_events")
    frozen, = a.peer.snapshot()["quota_grant_leases"]
    assert (frozen["state"], frozen["cost"], frozen["actual_cost"]) == ("released", 0, 0)
    # Deliver the lease alone, with an older timestamp than the reservation.
    frozen["updated_at"] = frozen["created_at"]-1
    b.peer.merge({"quota_grant_leases": [frozen, dict(frozen, state="committed")]})
    for node in nodes:
        assert query(node, "SELECT state FROM quota_grant_leases") == [{"state": "released"}]
        assert query(node, "SELECT used_valid,calls_valid,orphaned_locked_quota,status FROM quota_grants") == [
            dict(used_valid=0, calls_valid=0, orphaned_locked_quota=0, status="active")]


def _reserve_for_origins(writer, *origins):
    ids = []
    for index, origin in enumerate(origins, 42):
        _, key = writer.issue_or_get_discord_key(discord_id=str(index), username=f"member{index}")
        writer.grant_direct_ticket(str(index), BUCKET, 1)
        decision = writer.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False,
                                             _origin=(origin.peer.config.node_id, origin.peer.node_boot_seq))
        assert decision.allowed, decision.message
        ids.append(decision.reservation.lease_id)
    return ids


def _lease_states(store):
    return {r["lease_id"]: r["state"] for r in query(store, "SELECT lease_id,state FROM quota_grant_leases")}


def test_orphan_refund_restores_on_lease_only_merge_and_rejects_stale_snapshot(nodes):
    a, b = nodes
    lid, = _reserve_for_origins(a, a)
    a.settle_lease(lid, "orphaned_locked")
    before = a.peer.snapshot()
    b.peer.merge(before)
    assert b.refund_orphaned_locked_leases() == 0
    assert _lease_states(b) == {lid: "orphaned_locked"}
    assert query(b, "SELECT status FROM quota_grants") == [{"status": "exhausted"}]
    asyncio.run(a.peer.tick())
    after = a.peer.snapshot()
    entry, = after["quota_lease_refunds"]
    assert (entry["resolution"], entry["refunded_cost"], entry["comp_natural_key"]) == ("restored_in_place", 1, "")
    released, = after["quota_grant_leases"]
    assert (released["state"], released["cost"], released["actual_cost"]) == ("released", 0, 0)
    b.peer.merge({"quota_grant_leases": [released]})
    expected = [dict(status="active", orphaned_locked_quota=0, granted_quota=1)]
    sql = "SELECT status,orphaned_locked_quota,granted_quota FROM quota_grants"
    assert query(b, sql) == expected
    b.peer.merge(after)
    before["quota_grants"][0]["updated_at"] += 3600
    before["quota_grants"][0]["used_valid"] = 99
    b.peer.merge(before)
    b.peer.merge({"quota_lease_refunds": [dict(entry, refunded_cost=42, updated_at=time.time()+3600)]})
    for node in nodes:
        assert query(node, sql) == expected
        assert _lease_states(node) == {lid: "released"}
        assert query(node, "SELECT * FROM quota_lease_refunds") == [entry]


def test_orphan_refund_cutoff_guards_and_failover(nodes):
    a, b = nodes
    first, admin, later = _reserve_for_origins(a, a, a, a)
    for lid in (first, admin, later):
        a.settle_lease(lid, "orphaned_locked")
    ts = time.time()
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET created_at=? WHERE lease_id=?", (ts, first))
        conn.execute("UPDATE quota_grant_leases SET created_at=? WHERE lease_id=?", (ts+1, later))
        conn.execute("UPDATE quota_grant_leases SET is_admin_lease=1 WHERE lease_id=?", (admin,))
        conn.execute("""CREATE TRIGGER skip_release BEFORE UPDATE ON quota_grant_leases
            WHEN NEW.state='released' BEGIN SELECT RAISE(IGNORE); END""")
    assert a.refund_orphaned_locked_leases(now=ts) == 0
    assert not query(a, "SELECT * FROM quota_lease_refunds")
    with closing(a._connect()) as conn, conn:
        conn.execute("DROP TRIGGER skip_release")
        conn.execute("UPDATE quota_grants SET expires_at=? WHERE discord_id='42'", (ts,))
    assert a.refund_orphaned_locked_leases(now=ts+2) == 1
    assert a.refund_orphaned_locked_leases(now=ts+3) == 0
    asyncio.run(b.peer.promote())
    assert a.peer.is_fenced and b.peer.is_draw_primary()
    assert b.refund_orphaned_locked_leases(now=ts+4) == 0
    assert float(b.get_setting("v302_orphan_refund_cutoff_ts")) == ts
    assert _lease_states(b) == {first: "released", admin: "orphaned_locked", later: "orphaned_locked"}
    entry, = query(b, "SELECT * FROM quota_lease_refunds")
    comp, = query(b, "SELECT * FROM quota_grants WHERE window_idx<0")
    assert entry["lease_id"] == first and entry["comp_natural_key"] == b.grant_key(comp)
    # Even with a stale lease on disk, the inherited ledger alone prevents a second credit.
    with closing(b._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET state='orphaned_locked',cost=1 WHERE lease_id=?", (first,))
    assert b.refund_orphaned_locked_leases(now=ts+5) == 0
    assert query(b, "SELECT * FROM quota_grants WHERE window_idx<0") == [comp]


def test_orphan_refund_collision_and_ineligible_members(nodes):
    a, _ = nodes
    ids = _reserve_for_origins(a, a, a, a, a)
    for lid in ids:
        a.settle_lease(lid, "orphaned_locked")
    ts = time.time()
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET status='returned'")
        conn.execute("UPDATE discord_users SET is_banned=1 WHERE discord_id='43'")
        conn.execute("DELETE FROM discord_users WHERE discord_id='44'")
        conn.execute("INSERT INTO discord_pre_blacklist(entry_uid,discord_id) VALUES('blocked','45')")
        idx = a._compensation_window(conn, ids[0], db.pt_date_key(ts), "42", BUCKET)
    a.grant_direct_ticket("42", BUCKET, 3, window_idx=idx, now=ts, duration_minutes=60)
    assert a.refund_orphaned_locked_leases(now=ts) == 4
    grants = query(a, "SELECT * FROM quota_grants WHERE window_idx<0 ORDER BY id")
    assert [(r["window_idx"], r["granted_quota"], r["discord_id"]) for r in grants] == [
        (idx, 3, "42"), (idx-1, 1, "42")]
    assert len(query(a, "SELECT * FROM quota_lease_refunds WHERE resolution='ineligible'")) == 3


def test_start_boot_preserves_pending_and_retries_past_failures(nodes):
    a, _ = nodes
    pending, stale = _reserve_for_origins(a, a, a)
    a.peer._enqueue(dict(lease_id="missing", state="committed"))
    a.peer._enqueue(dict(lease_id=pending, state="committed"))
    a.peer.start_boot()
    try:
        assert _lease_states(a) == {pending: "reserved", stale: "released"}
        asyncio.run(a.peer.retry_settlements())
        assert _lease_states(a)[pending] == "committed"
        assert a.peer.snapshot()["pending_lease_ids"] == ["missing"]
    finally:
        a.peer.close_boot()


def test_start_boot_releases_lock_on_recovery_failure(nodes, monkeypatch):
    a, _ = nodes

    def fail(*args, **kwargs):
        raise RuntimeError("recovery failed")

    with monkeypatch.context() as patch:
        patch.setattr(a, "freeze_prior_boot", fail)
        with pytest.raises(RuntimeError, match="recovery failed"):
            a.peer.start_boot()
    a.peer.start_boot()
    a.peer.close_boot()


def test_retry_visits_entire_queue_after_timeout(nodes, monkeypatch):
    a, _ = nodes
    attempts = []

    async def deliver(payload):
        attempts.append(payload["lease_id"])
        if len(attempts) == 1:
            raise TimeoutError

    monkeypatch.setattr(a.peer, "_deliver", deliver)
    with closing(a._connect()) as conn, conn:
        conn.executemany("INSERT INTO pending_settlements VALUES(?,json_object('lease_id',?))",
                         [(str(i), str(i)) for i in range(52)])
    asyncio.run(a.peer.retry_settlements())
    assert len(attempts) == 52 and set(attempts) == a.peer.pending_lease_ids()


def test_pull_requires_explicit_queue_and_protects_both_nodes(nodes, monkeypatch):
    a, b = nodes
    remote, local, stale = _reserve_for_origins(a, b, b, b)
    b.peer._enqueue(dict(lease_id=remote, state="committed"))
    a.peer._enqueue(dict(lease_id=local, state="committed"))
    b.peer.start_boot()
    try:
        snapshot = b.peer.snapshot

        def legacy(*args, **kwargs):
            data = snapshot(*args, **kwargs)
            del data["pending_lease_ids"]
            return data

        monkeypatch.setattr(b.peer, "snapshot", legacy)
        pull(a)
        assert set(_lease_states(a).values()) == {"reserved"}
        monkeypatch.setattr(b.peer, "snapshot", snapshot)
        pull(a)
        assert _lease_states(a) == {remote: "reserved", local: "reserved", stale: "released"}
        asyncio.run(b.peer.retry_settlements())
        assert _lease_states(a)[remote] == "committed"
        assert not b.peer.pending_lease_ids()
    finally:
        b.peer.close_boot()


@pytest.mark.parametrize("legacy", [False, True])
def test_promotion_preserves_pending_and_requires_remote_queue(nodes, monkeypatch, legacy):
    a, b = nodes
    remote, remote_stale, local, local_stale = _reserve_for_origins(a, a, a, b, b)
    a.peer._enqueue(dict(lease_id=remote, state="committed"))
    b.peer._enqueue(dict(lease_id=local, state="committed"))
    # Advance both boots without invoking recovery on the outgoing writer.
    a.peer.node_boot_seq = b.peer.node_boot_seq = 1
    if legacy:
        data = a.peer.snapshot()
        del data["pending_lease_ids"]
        monkeypatch.setattr(a.peer, "snapshot", lambda: data)
    asyncio.run(b.peer.promote())
    assert _lease_states(b) == {
        remote: "reserved", remote_stale: "reserved" if legacy else "released",
        local: "reserved", local_stale: "released",
    }
    asyncio.run(b.peer.retry_settlements())
    asyncio.run(a.peer.retry_settlements())
    assert _lease_states(b)[local] == _lease_states(b)[remote] == "committed"


def test_active_active_shards_and_restart(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    a.grant_direct_ticket("42", BUCKET, 20)
    pull(b)
    async def run():
        await asyncio.gather(asyncio.to_thread(consume, a, key["key_value"], 3),
                             asyncio.to_thread(consume, b, key["key_value"], 4))
    asyncio.run(run())
    for _ in range(3):
        pull(a)
        pull(b)
    for node in (a, b, db.ZyStore(a.db_path, peer_config=a.peer.config, data_dir=a.peer.root)):
        assert node.get_key_by_value(key["key_value"])["total_used"] == 7
        assert query(node, "SELECT used_valid FROM quota_grants") == [{"used_valid": 7}]
        assert query(node, "SELECT success_count FROM daily_usage") == [{"success_count": 7}]*2
        assert len(query(node, "SELECT * FROM peer_usage_shards")) == 8


def test_preexisting_usage_is_seeded_once(nodes, tmp_path):
    a, b = nodes
    legacy = db.ZyStore(tmp_path/"old.db", peer_config=peer_sync.PeerConfig("old","primary","",""))
    _, row = legacy.issue_or_get_discord_key(discord_id="43", username="legacy")
    sample_capacity(legacy)
    legacy.grant_direct_ticket("43", BUCKET, 10)
    key = row["key_value"]
    consume(legacy, key, 2)
    for _ in range(2):
        old = db.ZyStore(legacy.db_path, peer_config=a.peer.config, data_dir=a.peer.root)
        b.peer.merge(old.peer.snapshot())
    assert b.get_key_by_value(key)["total_used"] == 2
    assert query(b, "SELECT success_count FROM daily_usage") == [{"success_count": 2}]*2


def test_archive_watermark_preserves_totals_on_pull_replay_and_restart(nodes):
    a, b = nodes
    # This UTC day is still the previous day in PT.
    cutoff_ts = datetime(2026, 1, 2, 3, tzinfo=timezone.utc).timestamp()
    now = cutoff_ts + 30 * 86400
    old, boundary = db.pt_date_key(cutoff_ts - 86400), db.pt_date_key(cutoff_ts)
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    with closing(a._connect()) as conn, conn:
        grant = conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status)
            VALUES (?,1,'42',?,8,'expired')""", (old, BUCKET))
        # The table is behind the shards. Four tickets represent only three calls.
        a.peer.bump(conn, "quota_grant", grant.lastrowid, 1, 4, 2)
        conn.execute("INSERT INTO peer_grant_call_shards VALUES ('node-sg',?,3,4,1)",
                     (f"{old}|1|42|{BUCKET}",))
        a.peer.bump(conn, "api_key_used", key["key_id"], 1, 4)
        for day in (old, boundary):
            conn.execute("INSERT INTO daily_usage VALUES ('42',?,?,4,0,1)", (day, BUCKET))
            a.peer.bump(conn, "daily_usage", f"42|{day}|{BUCKET}", 1, 4)
    stale = a.peer.snapshot()
    a.peer.prune_terminal_tables(now)
    pull(b)
    stale["system_settings"] = [dict(key="shard_archive_cutoff_pt", value=old, updated_at=now+100)]
    stale["quota_grants"][0].update(updated_at=now+100)
    for store in nodes:
        store.peer.merge(stale)
        assert store.get_setting("shard_archive_cutoff_pt") == boundary
        assert query(store, "SELECT pt_date FROM daily_usage") == [dict(pt_date=boundary)]
        # Simulate a legacy daily row left behind at startup.
        with closing(store._connect()) as conn, conn:
            conn.execute("INSERT INTO daily_usage VALUES ('42',?,?,4,0,1)", (old, BUCKET))
        restarted = db.ZyStore(store.db_path, peer_config=store.peer.config, data_dir=store.peer.root)
        assert query(restarted, "SELECT used_valid,calls_valid,junk_strikes FROM quota_grants") == [
            dict(used_valid=4, calls_valid=3, junk_strikes=2)]
        assert not query(restarted, "SELECT * FROM peer_grant_call_shards")
        assert query(restarted, "SELECT shard_kind,natural_key,count_a FROM peer_usage_shards ORDER BY shard_kind") == [
            dict(shard_kind="api_key_used", natural_key=key["key_id"], count_a=4),
            dict(shard_kind="daily_usage", natural_key=f"42|{boundary}|{BUCKET}", count_a=4)]
    a.peer.prune_terminal_tables(now - 86400)
    assert a.get_setting("shard_archive_cutoff_pt") == boundary


def test_offline_standby_absorbs_archived_grant_summary(nodes):
    primary, standby = nodes
    primary.issue_or_get_discord_key(discord_id="42", username="member")
    with closing(primary._connect()) as conn, conn:
        grant = conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status)
            VALUES ('2026-01-01',1,'42',?,8,'expired')""", (BUCKET,))
    standby.peer.merge(primary.peer.snapshot())
    sql = "SELECT used_valid,calls_valid,junk_strikes FROM quota_grants"
    assert query(standby, sql) == [dict(used_valid=0, calls_valid=0, junk_strikes=0)]

    # The standby missed every shard. Finalization leaves the grant's metadata clock tied.
    with closing(primary._connect()) as conn, conn:
        primary.peer.bump(conn, "quota_grant", grant.lastrowid, 1, 4, 2)
        conn.execute("INSERT INTO peer_grant_call_shards VALUES ('node-sg',?,3,4,1)",
                     (f"2026-01-01|1|42|{BUCKET}",))
    primary.peer.prune_terminal_tables(datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp())
    pull(standby)
    assert query(standby, sql) == [dict(used_valid=4, calls_valid=3, junk_strikes=2)]
    assert not query(standby, "SELECT * FROM peer_usage_shards WHERE shard_kind='quota_grant'")

    row, = query(primary, "SELECT * FROM quota_grants")
    row.update(used_valid=3, calls_valid=2, junk_strikes=3, updated_at=row["updated_at"] + 1)
    standby.peer.merge({"node_id": primary.peer.config.node_id, "quota_grants": [row]})
    assert query(standby, sql) == [dict(used_valid=4, calls_valid=3, junk_strikes=3)]
    primary.peer.merge(standby.peer.snapshot())
    assert query(primary, sql) == [dict(used_valid=4, calls_valid=3, junk_strikes=2)]


@pytest.mark.parametrize("cutoff_first", [False, True])
def test_archived_summary_supersedes_partial_standby_shards(nodes, cutoff_first):
    primary, standby = nodes
    primary.issue_or_get_discord_key(discord_id="42", username="member")
    natural = f"2026-01-01|1|42|{BUCKET}"
    with closing(primary._connect()) as conn, conn:
        grant = conn.execute("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status)
            VALUES ('2026-01-01',1,'42',?,4,'active')""", (BUCKET,))
        primary.peer.bump(conn, "quota_grant", grant.lastrowid, 1, 1, 0)
        conn.execute("INSERT INTO peer_grant_call_shards VALUES ('node-sg',?,1,1,1)", (natural,))
    stale = primary.peer.snapshot()
    standby.peer.merge(stale)
    sql = "SELECT used_valid,calls_valid,junk_strikes,status FROM quota_grants"
    assert query(standby, sql) == [dict(used_valid=1, calls_valid=1, junk_strikes=0, status="active")]
    with closing(primary._connect()) as conn, conn:
        primary.peer.bump(conn, "quota_grant", grant.lastrowid, 2, 3, 2)
        conn.execute("UPDATE peer_grant_call_shards SET v24_calls=3,v24_cost=4")
        conn.execute("UPDATE quota_grants SET status='exhausted'")
    primary.peer.prune_terminal_tables(datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp())
    final = primary.peer.snapshot()
    if cutoff_first:
        standby.peer.merge({"node_id": final["node_id"], "system_settings": final["system_settings"]})
    for snapshot in (final, stale, final):
        standby.peer.merge(snapshot)
        assert query(standby, sql) == [dict(used_valid=4, calls_valid=3, junk_strikes=2, status="exhausted")]
        assert not query(standby, "SELECT * FROM peer_usage_shards WHERE shard_kind='quota_grant'")
        assert not query(standby, "SELECT * FROM peer_grant_call_shards")


def test_archive_waits_for_inactive_grant_and_no_reservation(nodes):
    a, _ = nodes
    reserved, other = _reserve_for_origins(a, a, a)
    a.settle_lease(other, "released")
    now = time.time() + 32 * 86400
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET status='expired' WHERE discord_id='42'")
        for grant in conn.execute("SELECT * FROM quota_grants"):
            a.peer.bump(conn, "quota_grant", grant["id"], 1)
            conn.execute("INSERT INTO peer_grant_call_shards VALUES ('node-sg',?,1,1,1)", (a.grant_key(grant),))
    a.peer.prune_terminal_tables(now)
    assert len(query(a, "SELECT * FROM peer_usage_shards WHERE shard_kind='quota_grant'")) == 2
    assert len(query(a, "SELECT * FROM peer_grant_call_shards")) == 2
    # Shard archival is independent of the bidirectional lease deletion barrier.
    assert _lease_states(a) == {reserved: "reserved", other: "released"}
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET state='released'")
        conn.execute("UPDATE quota_grants SET status='expired'")
    a.peer.prune_terminal_tables(now)
    assert not query(a, "SELECT * FROM peer_usage_shards WHERE shard_kind='quota_grant'")
    assert not query(a, "SELECT * FROM peer_grant_call_shards")
    assert query(a, "SELECT used_valid FROM quota_grants") == [dict(used_valid=1)] * 2


def test_archived_grant_lease_only_merge_still_updates_locks(nodes):
    a, b = nodes
    lid, = _reserve_for_origins(a, a)
    a.settle_lease(lid, "orphaned_locked")
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE quota_grants SET status='expired', granted_quota=4, used_valid=2, calls_valid=1")
    a.peer.prune_terminal_tables(time.time() + 32 * 86400)
    pull(b)
    sql = "SELECT used_valid,calls_valid,orphaned_locked_quota FROM quota_grants"
    assert query(b, sql) == [dict(used_valid=2, calls_valid=1, orphaned_locked_quota=1)]
    lease, = query(a, "SELECT * FROM quota_grant_leases")
    b.peer.merge({"quota_grant_leases": [dict(lease, state="released", cost=0)]})
    assert query(b, sql) == [dict(used_valid=2, calls_valid=1, orphaned_locked_quota=0)]


def test_terminal_lease_ttl_protects_pending_reservations_and_both_clocks(nodes, monkeypatch):
    a, b = nodes
    # The later merge uses its own clock, by which time the boundary has passed.
    now = time.time() - 60
    cutoff = now - 30 * 86400
    old = cutoff - 60
    with closing(a._connect()) as conn, conn:
        conn.executemany("""INSERT INTO quota_grant_leases
            (lease_id,natural_key,bucket_id,grant_gen,write_epoch,origin_node,origin_boot_seq,
             is_admin_lease,cost,est_slots_bound,state,created_at,updated_at)
            VALUES (?,'','',1,1,'node-sg',1,1,0,0,?,?,?)""", [
                ("paid", "committed", old, old), ("free", "released", old, old),
                ("remote", "committed", old, old),
                ("queued", "committed", old, old), ("open", "reserved", old, old),
                ("locked", "orphaned_locked", old, old), ("updated", "released", old, now),
                ("created", "committed", now, old), ("boundary", "released", old, cutoff)])
    a.peer._enqueue(dict(lease_id="queued", state="committed"))
    b.peer._enqueue(dict(lease_id="remote", state="committed"))
    stale = a.peer.snapshot()
    pull(a)
    a.peer.prune_terminal_tables(now)
    assert "paid" in _lease_states(a) and not a.get_setting("lease_retention_cutoff_ts")
    pull(b)
    snapshot = b.peer.snapshot
    monkeypatch.setattr(b.peer, "snapshot", lambda *args, **kw: dict(snapshot(*args, **kw), pending_lease_ids=None))
    pull(a)
    a.peer.prune_terminal_tables(now)
    assert "free" in _lease_states(a) and not a.get_setting("lease_retention_cutoff_ts")
    monkeypatch.setattr(b.peer, "snapshot", snapshot)
    pull(a)
    a.peer.prune_terminal_tables(now)
    assert set(_lease_states(a)) == {"queued", "remote", "open", "locked", "updated", "created", "boundary"}
    assert float(a.get_setting("lease_retention_cutoff_ts")) == cutoff
    b.peer.merge(stale)
    assert set(_lease_states(b)) == {"open", "locked", "updated", "created"}


def test_lease_cutoff_blocks_stale_reservation_and_double_charge(nodes, monkeypatch):
    a, b = nodes
    lid, = _reserve_for_origins(a, b)
    pull(b)
    stale = b.peer.snapshot()
    assert _lease_states(b) == {lid: "reserved"}
    a.settle_lease(lid, "committed")
    # B goes offline before seeing the settlement and returns after the entire TTL.
    now = time.time() + 32 * 86400
    monkeypatch.setattr(time, "time", lambda: now)
    a.peer.prune_terminal_tables(now)
    assert _lease_states(a) == {lid: "committed"}
    # Exchange fresh full snapshots after the cutoff, then replay the original standby image.
    b.peer.pull_count = 0
    pull(b)
    assert _lease_states(b) == {lid: "committed"}
    pull(a)
    a.peer.prune_terminal_tables(now)
    assert not _lease_states(a)
    cutoff = now - 30 * 86400
    setting = next(r for r in a.peer.snapshot()["system_settings"] if r["key"] == "lease_retention_cutoff_ts")
    assert float(setting["value"]) == cutoff
    stale["system_settings"] = [dict(setting, value=str(cutoff - 3 * 86400), updated_at=now + 1)]
    a.peer.merge(stale)
    assert float(a.get_setting(setting["key"])) == cutoff
    assert not _lease_states(a)
    with pytest.raises(ValueError, match="Unknown lease"):
        a.settle_lease(lid, "committed")
    assert query(a, "SELECT total_used FROM api_keys") == [dict(total_used=1)]
    assert query(a, "SELECT used_valid,calls_valid FROM quota_grants") == [dict(used_valid=1, calls_valid=1)]
    # A new replica must apply the watermark before leases from the same snapshot.
    with closing(b._connect()) as conn, conn:
        conn.execute("DELETE FROM quota_grant_leases")
    b.peer.merge(dict(stale, system_settings=[setting]))
    assert not _lease_states(b) and float(b.get_setting(setting["key"])) == cutoff


def test_standalone_lease_cutoff_survives_restart_and_clock_rollback(tmp_path):
    config = peer_sync.PeerConfig("solo", "primary", "", "")
    solo = db.ZyStore(tmp_path / "solo.db", peer_config=config, data_dir=tmp_path)
    sample_capacity(solo)
    lid, = _reserve_for_origins(solo, solo)
    stale = solo.peer.snapshot()
    solo.settle_lease(lid, "released")
    now = time.time() + 32 * 86400
    solo.peer.prune_terminal_tables(now)
    assert not _lease_states(solo)
    restarted = db.ZyStore(solo.db_path, peer_config=config, data_dir=tmp_path)
    restarted.peer.prune_terminal_tables(now - 3 * 86400)
    restarted.peer.merge(stale)
    assert float(restarted.get_setting("lease_retention_cutoff_ts")) == now - 30 * 86400
    assert not _lease_states(restarted)


def test_recent_settlement_of_old_lease_replicates_past_cutoff(nodes):
    a, b = nodes
    lid, = _reserve_for_origins(a, b)
    pull(b)
    assert _lease_states(b) == {lid: "reserved"}
    now = time.time() + 32 * 86400
    a.peer.merge(b.peer.snapshot())
    a.peer._confirmed_through = now
    a.peer._peer_pending_lease_ids = frozenset({lid})
    a.peer.prune_terminal_tables(now)
    # Lease was created before cutoff, but settles recently (updated_at >= cutoff).
    with closing(a._connect()) as conn, conn:
        conn.execute("UPDATE quota_grant_leases SET state='committed',actual_cost=1,updated_at=? WHERE lease_id=?",
                     (now, lid))
    pull(b)
    assert _lease_states(b) == {lid: "committed"}


def test_refund_ledger_blocks_orphan_replay_without_terminal_row(nodes):
    a, b = nodes
    lid, = _reserve_for_origins(a, a)
    a.settle_lease(lid, "orphaned_locked")
    stale = a.peer.snapshot()
    b.peer.merge(stale)
    assert a.refund_orphaned_locked_leases() == 1
    ledger = a.peer.snapshot()["quota_lease_refunds"]
    b.peer.merge({"quota_lease_refunds": ledger})
    assert _lease_states(b) == {lid: "released"}
    for node in nodes:
        with closing(node._connect()) as conn, conn:
            conn.execute("DELETE FROM quota_grant_leases")
        node.peer.merge(stale)
        assert not _lease_states(node)
        assert query(node, "SELECT orphaned_locked_quota,status FROM quota_grants") == [
            dict(orphaned_locked_quota=0, status="active")]
        assert query(node, "SELECT * FROM quota_lease_refunds") == ledger


def prepare_draw(a, b):
    ts = db.next_pt_midnight_ts(time.time()) + 300
    a.set_settings({"lottery_window_times_bjt": "15:00,16:00,20:00"})
    a.upsert_bucket(BUCKET, daily_pool_override=120)
    a.issue_or_get_discord_key(discord_id="9", username="lottery")
    a.tick_lottery_and_audits(now=ts)
    pull(b)
    sample_capacity(b, ts)
    b.submit_or_update_lottery_application("9", BUCKET, 10, now=ts)
    for store in (a, b):
        sample_capacity(store, ts + 25*60)
    return ts + 25*60


def test_primary_collects_last_applications(nodes):
    a, b = nodes
    end = prepare_draw(a, b)
    b.tick_lottery_and_audits(now=end+1)
    assert not query(b, "SELECT * FROM quota_grants")
    asyncio.run(a.peer.tick(now=end+1))
    assert query(a, "SELECT status FROM lottery_applications") == [{"status": "won"}]
    pull(b)
    b.tick_lottery_and_audits(now=end+70)
    assert query(b, "SELECT granted_quota FROM quota_grants") == [{"granted_quota": 10}]


def test_secondary_failover(nodes):
    a, b = nodes
    end = prepare_draw(a, b)
    b.peer.primary_failures = 3
    assert not b.tick_lottery_and_audits(now=end+59)["settled_windows"]
    assert b.tick_lottery_and_audits(now=end+60)["settled_windows"]
    assert not b.tick_lottery_and_audits(now=end+61)["settled_windows"]
    pull(a)
    assert query(a, "SELECT granted_quota FROM quota_grants") == [{"granted_quota": 10}]


def test_file_manifest_and_deletion(nodes):
    a, b = nodes
    name = "aistudio/accounts/fixture.json"
    path = a.peer.root/name
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"name":"fixture"}')
    pull(b)
    assert (b.peer.root/name).read_bytes() == path.read_bytes()
    path.unlink()
    a.peer.deleted_file(name)
    pull(b)
    assert not (b.peer.root/name).exists()
    async def run():
        for rel in ("../.env", "/etc/passwd", "mihomo/profiles/../config.yaml",
                    "aistudio/accounts/../../.env", "gateway/egg_relay.db", r"mihomo/profiles/a\..\b"):
            target = "/__zy/peer/file?" + urlencode({"path":rel})
            resp = await b.peer.client.get(target, headers=peer_sync.signed_headers(b.peer.config, target))
            assert resp.status_code == 404
    asyncio.run(run())


def test_nested_account_metadata_and_deletion(nodes, monkeypatch):
    a, b = nodes
    folder = "aistudio/accounts/acc_demo1"
    meta = f"{folder}/meta.json"
    auth = f"{folder}/auth.json"
    registry = "aistudio/accounts/registry.json"
    (a.peer.root / folder).mkdir(parents=True)
    (a.peer.root / meta).write_bytes(b'{"id":"acc_demo1"}')
    (a.peer.root / registry).write_bytes(b'{"accounts":{"acc_demo1":{"id":"acc_demo1"}}}')
    (a.peer.root / auth).write_bytes(b'{"cookies":[{"name":"SAPISID","value":"v1"}]}')
    writes = []
    original = peer_sync._write_file

    def record_write(root, entry, data):
        writes.append(entry["path"])
        return original(root, entry, data)

    monkeypatch.setattr(peer_sync, "_write_file", record_write)
    assert asyncio.run(a.peer.notify_peer_changed())
    assert writes.index(auth) < writes.index(registry)
    assert writes.index(meta) < writes.index(registry)
    for name in (auth, meta, registry):
        assert (b.peer.root / name).read_bytes() == (a.peer.root / name).read_bytes()
    for name in (auth, meta):
        (a.peer.root / name).unlink()
        a.peer.deleted_file(name)
    assert asyncio.run(a.peer.notify_peer_changed())
    assert not (b.peer.root / folder).exists()
    assert (b.peer.root / registry).is_file()


def test_key_and_portal_miss(nodes, monkeypatch):
    a, b = nodes
    b.set_settings({"public_base_url": "https://charity.example.org"})
    monkeypatch.setattr(db, "_GLOBAL_STORE", b)
    _, key = a.issue_or_get_discord_key(discord_id="16", username="key-miss")
    found, _ = asyncio.run(gw._verify_any_key(key["key_value"]))
    assert found["key_id"] == key["key_id"]
    asyncio.run(gw._verify_any_key("sk-not-a-key"))
    assert b.peer.pull_count == 1
    a.issue_or_get_discord_key(discord_id="17", username="portal")
    b.peer._last_fast = -100
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw.app), base_url="https://charity.example.org",
                cookies={discord_auth.PORTAL_COOKIE_NAME: discord_auth.issue_portal_session("17")}) as client:
            assert (await client.get("/api/portal/records")).status_code == 200
    asyncio.run(run())
    assert b.get_discord_user("17")


def test_cross_node_oauth_state_handoff_and_replay_rejection(monkeypatch):
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "shared-test-only-portal-secret-1234567890")
    state = discord_auth.issue_oauth_state(return_to="/portal#tickets")
    # Simulate callback landing on sister node B whose local _OAUTH_NONCES never saw the login request
    discord_auth._OAUTH_NONCES.clear()
    ok1, ret1 = discord_auth.consume_oauth_state(state)
    assert ok1 is True and ret1 == "/portal#tickets"
    # Replay on the same node is strictly rejected
    ok2, _ = discord_auth.consume_oauth_state(state)
    assert ok2 is False


def test_primary_ignores_newer_standby_accounts_and_tombstones(nodes):
    active, standby = nodes
    folder = "aistudio/accounts/acc_demo"
    files = [f"{folder}/auth.json", f"{folder}/meta.json", "aistudio/accounts/registry.json"]
    for node, payload in ((active, b'{"version":"active"}'), (standby, b'{"version":"standby"}')):
        (node.peer.root / folder).mkdir(parents=True)
        for name in files:
            path = node.peer.root / name
            path.write_bytes(payload)
            if node is active:
                peer_sync.os.utime(path, (100, 100))
    extra = "aistudio/accounts/acc_new/auth.json"
    (standby.peer.root / extra).parent.mkdir()
    (standby.peer.root / extra).write_bytes(b"{}")
    pull(active)
    assert not (active.peer.root / extra).exists()
    for name in files:
        assert (active.peer.root / name).read_bytes() == b'{"version":"active"}'

    # A legacy peer can still advertise file and directory tombstones.
    names = [*files, folder, "aistudio/accounts"]
    gone = dict.fromkeys(names, 9999999999)
    snapshot = {"peer_tombstones": [
        {"entity_type": "file", "entity_key": name, "deleted_at": ts, "origin_node": "node-hk"}
        for name, ts in gone.items()
    ]}
    assert not active.peer.merge(snapshot)
    assert not query(active, "SELECT * FROM peer_tombstones WHERE entity_type='file'")
    asyncio.run(active.peer._sync_files(active.peer.client, [], gone))
    pull(standby)
    for name in files:
        for node in nodes:
            assert (node.peer.root / name).read_bytes() == b'{"version":"active"}'


def test_promotion_during_account_download_prevents_replica_write(nodes, monkeypatch):
    active, standby = nodes
    name = "aistudio/accounts/registry.json"
    path = active.peer.root / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{}")
    entry = peer_sync._manifest(active.peer.root)[name]

    async def promote(*_args):
        monkeypatch.setattr(standby.peer, "is_draw_primary", lambda: True)
        return httpx.Response(200, content=b"{}")

    monkeypatch.setattr(standby.peer, "_get", promote)
    asyncio.run(standby.peer._sync_files(standby.peer.client, [entry], {}))
    assert not (standby.peer.root / name).exists()


def test_merge_applies_incoming_shards_before_advancing_archive_watermark(nodes):
    active, standby = nodes
    old_day = "2026-01-01"
    cutoff_pt = "2026-02-01"
    natural = f"{old_day}|1|42|pg-gemini-4-carbon"
    now = 1_770_000_000.0
    for node in (active, standby):
        node.issue_or_get_discord_key(discord_id="42", username="u42")
        with closing(node._connect()) as conn, conn:
            conn.execute("""INSERT INTO quota_grants
                (pt_date,window_idx,discord_id,bucket_id,granted_quota,used_valid,calls_valid,
                 status,audit_status,created_at,updated_at)
                VALUES(?,1,'42','pg-gemini-4-carbon',5,0,0,'expired','passed',?,?)""",
                (old_day, now - 40 * 86400, now - 35 * 86400))
    # Snapshot carries both an advancing archive watermark and pre-archive shard counters.
    snapshot = {
        "node_id": active.peer.config.node_id,
        "system_settings": [{"key": "shard_archive_cutoff_pt", "value": cutoff_pt, "updated_at": now}],
        "peer_usage_shards": [{
            "origin_node": active.peer.config.node_id, "shard_kind": "quota_grant",
            "natural_key": natural, "count_a": 4, "count_b": 0, "updated_at": now - 35 * 86400,
        }],
        "peer_grant_call_shards": [{
            "origin_node": active.peer.config.node_id, "natural_key": natural,
            "v24_calls": 2, "v24_cost": 4, "updated_at": now - 35 * 86400,
        }],
    }
    standby.peer.merge(snapshot)
    with closing(standby._connect()) as conn:
        row = conn.execute("""SELECT used_valid,calls_valid FROM quota_grants
            WHERE pt_date=? AND window_idx=1 AND discord_id='42'""", (old_day,)).fetchone()
        assert (row["used_valid"], row["calls_valid"]) == (4, 2)
        assert conn.execute("SELECT value FROM system_settings WHERE key='shard_archive_cutoff_pt'").fetchone()[0] == cutoff_pt
        assert conn.execute("SELECT COUNT(*) FROM peer_usage_shards WHERE natural_key=?", (natural,)).fetchone()[0] == 0


def test_merged_terminal_lease_reconciles_live_inflight_across_failback(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="55", username="failback")
    grant = a.grant_direct_ticket("55", BUCKET, 1)
    pull(b)
    dec = asyncio.run(b.peer.reserve_request(key["key_value"], BUCKET))
    assert dec.allowed and dec.reservation is not None
    res = dec.reservation
    assert res.lease_id in a._live_reservations
    assert sum(a._inflight_grants_by_gen.values()) == 1

    asyncio.run(b.peer.promote())
    asyncio.run(b.peer.finish_request(res, False))
    assert res.released
    pull(a)
    assert res.lease_id not in a._live_reservations
    assert not a._inflight_grants_by_gen

    asyncio.run(a.peer.promote())
    retry = a.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False)
    assert retry.allowed, retry.message
    a.release_quota_slot(retry.reservation)
    assert not a.has_grant_inflight(grant["id"])
    returned = a.release_active_grant("55", grant_id=grant["id"])
    assert returned["ok"] and returned["returned"] == 1


def test_acknowledged_standby_settlement_clears_local_lease_before_emergency_promote(nodes, monkeypatch):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="56", username="emerg")
    a.grant_direct_ticket("56", BUCKET, 2)
    pull(b)
    dec = asyncio.run(b.peer.reserve_request(key["key_value"], BUCKET))
    assert dec.allowed and dec.reservation is not None
    res = dec.reservation
    assert _lease_states(b) == {res.lease_id: "reserved"}

    asyncio.run(b.peer.finish_request(res, True))
    assert res.committed and not b.peer.pending_lease_ids()
    assert _lease_states(b) == {res.lease_id: "committed"}

    monkeypatch.setattr(b.peer, "_post_peer", AsyncMock(side_effect=httpx.ConnectError("primary offline")))
    asyncio.run(b.peer.promote(emergency=True))
    b.grant_direct_ticket("56", BUCKET, 2)
    next_dec = b.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False)
    assert next_dec.allowed, next_dec.message
    b.release_quota_slot(next_dec.reservation)


def test_uncertain_standby_reserve_cancels_absent_lease_and_blocks_delayed_reserve(nodes, monkeypatch):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="57", username="absent")
    a.grant_direct_ticket("57", BUCKET, 2)
    pull(b)

    with monkeypatch.context() as patch:
        patch.setattr(b.peer, "_post_peer", AsyncMock(side_effect=httpx.ConnectError("unreachable")))
        dec = asyncio.run(b.peer.reserve_request(key["key_value"], BUCKET, lease_id="unsent-lease"))
        assert not dec.allowed and dec.status_code == 503
        assert not b.peer.pending_lease_ids()

    with monkeypatch.context() as patch:
        patch.setattr(b.peer, "_post_peer", AsyncMock(side_effect=httpx.ReadTimeout("timed out")))
        dec = asyncio.run(b.peer.reserve_request(key["key_value"], BUCKET, lease_id="absent-lease"))
        assert not dec.allowed and dec.status_code == 503
        assert b.peer.pending_lease_ids() == {"absent-lease"}

    asyncio.run(b.peer.retry_settlements())
    assert not b.peer.pending_lease_ids()
    assert _lease_states(a)["absent-lease"] == "released"

    with pytest.raises(ValueError, match="already cancelled"):
        a.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False, _lease_id="absent-lease")


def test_emergency_promote_releases_old_primary_leases_and_blocks_delayed_replicate(nodes, monkeypatch):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="58", username="emg_old")
    a.grant_direct_ticket("58", BUCKET, 2)
    pull(b)
    dec = asyncio.run(a.peer.reserve_request(key["key_value"], BUCKET))
    assert dec.allowed and _lease_states(b)[dec.reservation.lease_id] == "reserved"
    # A known remote-pending commit stays reserved even if _sync_files fails after DB merge.
    kept_id, = _reserve_for_origins(a, a)
    a.peer._enqueue(dict(lease_id=kept_id, state="committed"))
    with monkeypatch.context() as patch:
        patch.setattr(b.peer, "_sync_files", AsyncMock(side_effect=httpx.ConnectError("file sync failed")))
        assert not asyncio.run(b.peer.pull())
    assert kept_id in (b.peer._peer_pending_lease_ids or ())
    # A settles locally and goes offline before snapshot reaches B; B also restarts before takeover.
    asyncio.run(a.peer.finish_request(dec.reservation, True))
    restarted_b = db.ZyStore(b.db_path, peer_config=b.peer.config, data_dir=b.peer.root)
    sample_capacity(restarted_b)
    monkeypatch.setattr(restarted_b.peer, "_post_peer", AsyncMock(side_effect=httpx.ConnectError("offline")))
    asyncio.run(restarted_b.peer.promote(emergency=True))
    assert _lease_states(restarted_b)[dec.reservation.lease_id] == "released"
    assert _lease_states(restarted_b)[kept_id] == "reserved"
    restarted_b.grant_direct_ticket("58", BUCKET, 2)
    next_dec = restarted_b.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False)
    assert next_dec.allowed, next_dec.message
    restarted_b.release_quota_slot(next_dec.reservation)


def test_delayed_replicate_cannot_resurrect_acknowledged_cancel(nodes):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="59", username="delayed_rep")
    a.grant_direct_ticket("59", BUCKET, 2)
    pull(b)
    res = a.acquire_quota_slot(key["key_value"], BUCKET, check_rpm=False).reservation
    lease, = query(a, "SELECT * FROM quota_grant_leases")
    b.peer._enqueue(dict(lease_id=res.lease_id, state="released"))
    b.peer._acknowledge(dict(lease_id=res.lease_id, state="released"), {"state": "released", "actual_cost": 0})
    assert _lease_states(b)[res.lease_id] == "released"
    ack = asyncio.run(b.peer.lease_rpc("replicate-lease", {"lease": lease}, a.peer.config.node_id))
    assert not ack["ok"] and _lease_states(b)[res.lease_id] == "released"


def test_replicate_lease_syncs_missing_grant_before_promotion_commit(nodes, monkeypatch):
    a, b = nodes
    _, key = a.issue_or_get_discord_key(discord_id="60", username="fresh_grant")
    pull(b)
    # Issue grant on A after B's last pull so B lacks the grant row before reservation.
    a.grant_direct_ticket("60", BUCKET, 2)
    assert not query(b, "SELECT * FROM quota_grants")
    dec = asyncio.run(b.peer.reserve_request(key["key_value"], BUCKET))
    assert dec.allowed and query(b, "SELECT * FROM quota_grants")
    res = dec.reservation
    # Primary vanishes before commit; B promotes and settles the queued commit locally.
    b.peer._enqueue(dict(lease_id=res.lease_id, state="committed", forwarded=True, total_tokens=10, record_error=False))
    monkeypatch.setattr(b.peer, "_post_peer", AsyncMock(side_effect=httpx.ConnectError("offline")))
    asyncio.run(b.peer.promote(emergency=True))
    asyncio.run(b.peer.retry_settlements())
    assert not b.peer.pending_lease_ids()
    assert _lease_states(b)[res.lease_id] == "committed"
