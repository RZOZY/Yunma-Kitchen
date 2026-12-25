"""Exercise two independent stores through actual signed ASGI requests, without network access."""
import asyncio
import time
from contextlib import closing
from datetime import datetime, timezone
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
    assert len(query(a, "SELECT * FROM upstream_attempt_events")) == 1
    frozen, = a.peer.snapshot()["quota_grant_leases"]
    assert frozen["state"] == "orphaned_locked"
    # Deliver the lease alone, with an older timestamp than the reservation.
    frozen["updated_at"] = frozen["created_at"]-1
    b.peer.merge({"quota_grant_leases": [frozen, dict(frozen, state="committed")]})
    for node in nodes:
        assert query(node, "SELECT state FROM quota_grant_leases") == [{"state": "orphaned_locked"}]
        assert query(node, "SELECT used_valid,calls_valid,orphaned_locked_quota,status FROM quota_grants") == [
            dict(used_valid=0, calls_valid=0, orphaned_locked_quota=1, status="exhausted")]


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
