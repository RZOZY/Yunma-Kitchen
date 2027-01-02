"""Offline gateway contract checks for two signed peers, service probes and user actions."""
import asyncio
import hashlib
import json
import re
import secrets
from contextlib import closing
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw
from gateway.zy import db, discord_auth, mihomo_mgr, peer_sync, vps_monitor
from gateway.zy._mihomo.config_builder import LAN_RULES, _google_rules
from gateway.zy.identity import member_token, resolve

ROOT = "/__zy/admin/"
HOST = "admin.charity.example.org"


def assert_private(data):
    text = json.dumps(data) if not isinstance(data, str) else data
    assert "#u_" not in text
    assert not re.search(r"(?<!\d)\d{17,20}(?!\d)", text)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "test-only-shared-admin-secret")
    monkeypatch.setenv("GATEWAY_PORTAL_SECRET", "test-only-shared-portal-secret")
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "test-password")
    monkeypatch.setattr(gw, "_LOGIN_FAILS", {})
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", HOST)
    monkeypatch.setattr(gw, "_client", None)
    monkeypatch.setattr(discord_auth, "LOGIN_IP_LIMITER", db.SlidingWindowRateLimiter(window_seconds=60))
    monkeypatch.setenv("GATEWAY_DEFAULT_PRIMARY", "node-hk")
    nodes = []
    for name, role in [("node-sg", "primary"), ("node-hk", "secondary")]:
        root = tmp_path / name
        config = peer_sync.PeerConfig(name, role, "https://peer.example.org", "test-only-peer-secret")
        nodes.append(db.ZyStore(root/"gateway/egg_relay.db", data_dir=root, peer_config=config))
    a, b = nodes
    for local, remote in ((a, b), (b, a)):
        local.set_settings({"public_base_url": "https://charity.example.org"})
        app = FastAPI()
        peer_sync.register_peer_routes(app, lambda other=remote: other)
        local.peer.client = httpx.AsyncClient(base_url=local.peer.config.url, transport=httpx.ASGITransport(app=app))
    monkeypatch.setattr(db, "_GLOBAL_STORE", a)
    yield a, b
    for store in nodes:
        asyncio.run(store.peer.client.aclose())


def admin():
    client = TestClient(gw.app, base_url="https://"+HOST, follow_redirects=False)
    assert client.post("/__gateway/login", json={"password": "test-password"}).status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["gw_csrf"]
    return client


@pytest.mark.parametrize("first,lifetime", [(0, 45), (1, 450)])
def test_ssh_ticket_is_single_use_across_nodes(pair, monkeypatch, first, lifetime):
    ticket = secrets.token_urlsafe(32)
    exp = time.time() + lifetime
    saved = json.dumps({"ticket": ticket, "exp": exp})
    for store in pair:
        (store.db_path.parent / ".ssh_sso_ticket.json").write_text(saved, encoding="utf-8")

    def redeem(store):
        monkeypatch.setattr(db, "_GLOBAL_STORE", store)
        monkeypatch.setenv("GATEWAY_DB_PATH", str(store.db_path))
        client = TestClient(gw.app, base_url="https://" + HOST, follow_redirects=False)
        return client.get(ROOT + "ssh-sso", params={"t": ticket})

    ok = redeem(pair[first])
    assert ok.status_code == 302 and ok.headers["location"] == "/admin"
    assert {"gw_admin", "gw_stepup"} <= set(ok.cookies)
    replay = redeem(pair[1-first])
    assert replay.status_code == 302 and replay.headers["location"] == "/login"
    assert not {"gw_admin", "gw_stepup"}.intersection(replay.cookies)
    nonce = "ssh_sso:" + hashlib.sha256(ticket.encode()).hexdigest()
    for store in pair:
        snapshot = store.peer.admin_snapshot()
        claim, = snapshot["admin_auth_nonces"]
        assert claim["nonce"] == nonce
        assert claim["expires_at"] == max(claim["updated_at"] + 600, exp + 300)
        assert len(snapshot["admin_unlock_leases"]) == 1


def test_ssh_ticket_fails_closed_without_authority(pair, monkeypatch):
    standby, _ = pair
    monkeypatch.setenv("GATEWAY_DB_PATH", str(standby.db_path))
    ticket = secrets.token_urlsafe(32)
    (standby.db_path.parent / ".ssh_sso_ticket.json").write_text(
        json.dumps({"ticket": ticket, "exp": time.time() + 45}), encoding="utf-8")

    async def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(standby.peer, "_post_peer", offline)
    client = TestClient(gw.app, base_url="https://" + HOST, follow_redirects=False)
    response = client.get(ROOT + "ssh-sso", params={"t": ticket})
    assert response.status_code == 302 and response.headers["location"] == "/login"
    assert not {"gw_admin", "gw_stepup"}.intersection(response.cookies)
    assert not standby.peer.admin_snapshot()["admin_unlock_leases"]


def test_history_buckets_counts_and_retention(pair):
    a, _ = pair
    base = 7200 * 240000
    for dt, status in [(-1, 200), (0, 200), (10, 399), (15, 102), (27, 429), (59, 0), (60, 200)]:
        a.record_log(key_id="k", key_name="key", model="m", status_code=status, duration_ms=10, now=base+dt)
    for dt, cpu in [(0, 10), (30, 20), (65, 40), (900, 70)]:
        a.record_vps_metrics_sample("node-sg", dict(cpu_percent=cpu, mem_used_mb=200, net_rx_kbps=60),
                                    now=base+dt)
    def points(key):
        return a.query_vps_metrics_history(key, now=base+910)["series"]["node-sg"]
    short = points("1h")
    assert [p["ts"] for p in short] == [base, base+60, base+900]
    assert (short[0]["req_ok"], short[0]["req_err"], short[1]["req_ok"]) == (2, 2, 1)
    mid = points("24h")
    assert len(mid) == 2 and mid[0]["cpu_percent"] == 30 and mid[0]["cpu_peak"] == 40
    assert (mid[0]["req_ok"], mid[0]["req_err"]) == (3, 2)
    long = points("7d")
    assert len(long) == 1 and long[0]["mem_used_mb"] == 200 and long[0]["net_rx_kbps"] == 60
    a.record_vps_metrics_sample("node-sg", {}, now=base+8*86400)
    with closing(a._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM vps_metrics_history").fetchone()[0] == 1


def test_stale_retired_rows_hidden_from_latest_history_and_snapshots(pair):
    store, _ = pair
    now = int(time.time())
    store.record_vps_metrics_sample("altare-sg", {"cpu_percent": 23}, now=now-2*86400)
    store.record_vps_metrics_sample("node-sg", {"cpu_percent": 45}, now=now)
    with closing(store._connect()) as conn, conn:
        store.peer.tombstone(conn, "retired_vps_node", "node-sg", now)
        conn.execute("INSERT INTO vps_metrics_history(node_id,ts,updated_at) VALUES('azure-hk',?,?)", (now, now))
    assert store.latest_vps_metrics() == {}
    assert store.latest_vps_metrics(remote=True)["node_id"] == "altare-sg"
    history = store.query_vps_metrics_history("7d", now=now)
    assert set(history["series"]) == set(history["quota_map"]) == {"altare-sg"}
    exported, = store.peer.snapshot()["vps_metrics_history"]
    assert exported["node_id"] == "altare-sg"
    assert not store.peer.snapshot(metrics_since=now-3600)["vps_metrics_history"]


def test_retired_primary_rejected_before_pull_and_for_known_targets(pair, monkeypatch):
    store, _ = pair
    peer = store.peer

    def rejected(target):
        with pytest.raises(ValueError, match="^未知的主站节点$"):
            asyncio.run(peer.switch_primary(target, confirm_old_primary_halted=True))
        assert not store.get_setting("cluster_primary_node", "")

    assert not peer.last_peer_node_id
    rejected("azure-hk")
    with closing(store._connect()) as conn, conn:
        conn.execute("INSERT INTO vps_metrics_history(node_id,ts) VALUES('azure-hk',1)")
        peer.tombstone(conn, "retired_vps_node", peer.config.node_id, time.time())
    peer.last_peer_node_id = "node-hk"
    rejected("azure-hk")
    rejected(peer.config.node_id)
    peer.last_peer_node_id = "azure-hk"
    rejected("azure-hk")
    peer.last_peer_node_id = "node-hk"
    monkeypatch.setenv("GATEWAY_DEFAULT_PRIMARY", "azure-hk")
    rejected("azure-hk")


def test_dual_history_overview_and_retired_ops(pair, monkeypatch):
    a, b = pair
    now = time.time()
    for node in pair:
        node.record_vps_metrics_sample(node.peer.config.node_id, {"cpu_percent": 25}, ts=now-60, now=now)
    old = b.peer.snapshot()
    assert not b.peer.snapshot(since=now)["vps_metrics_history"]
    b.record_vps_metrics_sample("node-hk", {"cpu_percent": 51}, ts=now-60, now=now+1)
    b.peer.local_services = {"gateway": {"online": True}}
    assert asyncio.run(a.peer.pull())
    assert a.peer.remote_telemetry["services"] == b.peer.local_services
    a.peer.merge(old)
    assert asyncio.run(b.peer.pull())
    for store in pair:
        series = store.query_vps_metrics_history("1h")["series"]
        assert set(series) == {"node-sg", "node-hk"}
        assert series["node-hk"][0]["cpu_percent"] == 51

    c = admin()
    assert TestClient(gw.app, base_url="https://"+HOST).get(ROOT+"vps/history").status_code == 401
    history = c.get(ROOT+"vps/history?range=1h").json()
    assert history["retention_days"] == 7 and history["current_node"] == "node-sg"
    assert len(history["series"]["node-sg"]) == 2
    a.peer.remote_telemetry = {}
    overview = c.get(ROOT+"overview").json()
    assert {"vps", "services", "summary", "matrix", "peer_sync"} <= overview.keys()
    assert [n["node_id"] for n in overview["nodes"]] == ["node-hk", "node-sg"]
    assert all(n["online"] for n in overview["nodes"])
    assert overview["nodes"][0]["services"]["gateway"]["online"]
    a.peer.remote_telemetry["captured_at"] -= 500
    assert not c.get(ROOT+"overview").json()["nodes"][0]["online"]

    assert c.get(ROOT+"ops/logs?component=gateway").status_code == 404
    assert c.get(ROOT+"ops/logs?component=gateway&node=node-hk").status_code == 404
    assert c.post(ROOT+"ops/restart", json={"component": "gateway"}).status_code == 404
    retired = "/__zy/peer/ops-logs?component=gateway"
    headers = peer_sync.signed_headers(a.peer.config, retired)
    assert asyncio.run(a.peer.client.get(retired, headers=headers)).status_code == 404
    monkeypatch.setattr(db, "_GLOBAL_STORE", b)
    assert c.get(ROOT+"overview").json()["nodes"][0]["is_current"]


def test_standalone_first_load(pair, monkeypatch, tmp_path):
    s = db.ZyStore(tmp_path/"solo.db", peer_config=peer_sync.PeerConfig("solo", "primary", "", ""))
    monkeypatch.setattr(db, "_GLOBAL_STORE", s)
    c = admin()
    assert c.get(ROOT+"overview").json()["nodes"][0]["node_id"] == "solo"
    assert len(c.get(ROOT+"vps/history").json()["series"]["solo"]) == 1
    s.record_vps_metrics_sample("other", {"cpu_percent": 20})
    fallback = c.get(ROOT+"overview").json()["nodes"][1]
    assert fallback["node_id"] == "other" and fallback["vps"]["cpu_percent"] == 20 and not fallback["online"]


def test_transient_tombstone_ttl_requires_bidirectional_confirmation(pair):
    standby, primary = pair
    now = time.time()
    cutoff = now - 30 * 86400
    permanent = {"member_purge", "admin_passkey", "pre_blacklist", "discord_user", "api_key", "file", "retired_vps_node"}
    transient = {"lottery_app", "observed_ua"}
    with closing(primary._connect()) as conn, conn:
        for kind in permanent | transient:
            primary.peer.tombstone(conn, kind, "old", cutoff - 60)
        primary.peer.tombstone(conn, "observed_ua", "boundary", cutoff)

    def old_kinds():
        with closing(primary._connect()) as conn:
            return {r[0] for r in conn.execute("SELECT entity_type FROM peer_tombstones WHERE entity_key='old'")}

    standby.peer.prune_terminal_tables(now)
    assert not standby.get_setting("shard_archive_cutoff_pt", "")
    assert asyncio.run(primary.peer.pull())
    primary.peer.prune_terminal_tables(now)
    assert old_kinds() == permanent | transient
    assert asyncio.run(standby.peer.pull())
    # The standby's next signed response acknowledges applying the primary's snapshot.
    assert asyncio.run(primary.peer.pull())
    primary.peer.prune_terminal_tables(now)
    assert old_kinds() == permanent
    with closing(primary._connect()) as conn:
        assert conn.execute("SELECT 1 FROM peer_tombstones WHERE entity_key='boundary'").fetchone()
    primary.peer.merge(standby.peer.snapshot())
    assert old_kinds() == permanent


def test_oauth_handoff_replay_and_restart(pair, monkeypatch):
    a, b = pair
    a.set_settings({"discord_client_id": "test-id", "discord_client_secret": "test-secret",
                    "admin_discord_id": "42", "admin_sessions_ver": "3"})
    assert asyncio.run(b.peer.pull())
    async def complete(**kwargs):
        assert kwargs["store"] is b
        return discord_auth.OAuthOutcome(True, "", "", user={"discord_id": "42"})

    def discord(req):
        return httpx.Response(200, json={"id": "42"} if req.method == "GET" else {"access_token": "mock"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(discord))
    monkeypatch.setattr(gw, "_client", http)
    monkeypatch.setattr(discord_auth, "complete_discord_oauth_detailed", complete)
    for prefix in ("", "admin-"):
        monkeypatch.setattr(db, "_GLOBAL_STORE", a)
        base = "https://" + (HOST if prefix else "charity.example.org")
        c = TestClient(gw.app, base_url=base, follow_redirects=False)
        start = c.get("/auth/discord/"+prefix+"login")
        assert "Path=/;" in start.headers["set-cookie"]
        original = start.headers["set-cookie"].split(";")[0]
        query = parse_qs(urlsplit(start.headers["location"]).query)
        callback = "/auth/discord/"+prefix+"callback"
        params = {"state": query["state"][0]}
        monkeypatch.setattr(db, "_GLOBAL_STORE", b)
        c.get(callback, params=params)
        if prefix:
            c.get(callback, params={**params, "error": "access_denied"})
        params["code"] = "real"
        assert c.get(callback, params=params, headers={"Sec-Purpose": "prefetch"}).status_code == 204
        done = c.get(callback, params=params)
        assert done.status_code == 302
        assert "Path=/;" in done.headers["set-cookie"]
        assert done.headers["location"] == ("/admin" if prefix else "/portal?login=success")
        monkeypatch.setattr(db, "_GLOBAL_STORE", a)
        again = c.get(callback, params=params, headers={"cookie": original})
        assert ("error=" if prefix else "invalid_oauth_state") in again.headers["location"]

    # Mobile WebView App-Link simulation: 200 OK page load pre-seeds ctx cookie, 302 Set-Cookie is dropped
    for prefix, pre_url in (("", "/api/portal/gate"), ("admin-", "/__zy/admin/auth/public-options")):
        monkeypatch.setattr(db, "_GLOBAL_STORE", a)
        base = "https://" + (HOST if prefix else "charity.example.org")
        mob = TestClient(gw.app, base_url=base, follow_redirects=False)
        assert mob.get(pre_url).status_code == 200
        ctx_name = "zy_admin_oauth_ctx" if prefix else "zy_oauth_ctx"
        ctx_val = mob.cookies.get(ctx_name)
        assert ctx_val
        start = mob.get("/auth/discord/" + prefix + "login")
        st = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        # Simulate Android WebView dropping the 302 zy_oauth_<hash> cookie while keeping pre-seeded 200-OK ctx cookie
        mob.cookies.clear()
        mob.cookies.set(ctx_name, ctx_val)
        monkeypatch.setattr(db, "_GLOBAL_STORE", b)
        # Attacker browser without ctx cookie is still strictly blocked (Login-CSRF prevented, nonce not burned)
        attacker = TestClient(gw.app, base_url=base, follow_redirects=False)
        csrf_try = attacker.get("/auth/discord/" + prefix + "callback", params={"code": "real", "state": st})
        assert ("error=" if prefix else "invalid_oauth_state") in csrf_try.headers["location"]
        # Legitimate mobile browser succeeds on the very first attempt!
        ok_cb = mob.get("/auth/discord/" + prefix + "callback", params={"code": "real", "state": st})
        assert ok_cb.headers["location"] == ("/admin" if prefix else "/portal?login=success")
    asyncio.run(http.aclose())
    assert b.consume_once_nonce("portal_oauth", "persist", time.time()+30)
    restarted = db.ZyStore(b.db_path, peer_config=b.peer.config, data_dir=b.peer.root)
    assert not restarted.consume_once_nonce("portal_oauth", "persist", time.time()+30)
    assert not restarted.consume_once_nonce("portal_oauth", "expired", time.time()-5)


def test_batch_controls_and_partial_failure(pair, monkeypatch):
    a, b = pair
    _, key = a.issue_or_get_discord_key(discord_id="42", username="member")
    assert asyncio.run(b.peer.pull())
    c = admin()
    path = ROOT+"discord-users/batch"
    assert c.post(path, json={"action": "ban", "discord_ids": ["42"]},
                  headers={"X-CSRF-Token": "bad"}).status_code == 403
    for ids in (None, [], [2], [" "], "42", [str(i) for i in range(201)]):
        assert c.post(path, json={"action": "ban", "discord_ids": ids}).status_code == 400
    assert c.post(path, json={"action": "bogus", "discord_ids": ["42"]}).status_code == 400
    for action in ("ban", "unban", "clear_risk", "clear_penalties", "reset_key", "kick_delete"):
        if action == "clear_risk":
            with closing(a._connect()) as conn, conn:
                conn.execute("UPDATE discord_users SET ua_flag_count=2 WHERE discord_id='42'")
        if action == "clear_penalties":
            a.update_discord_user("42", {"penalty_stacks": 3})
        data = c.post(path, json={"action": action, "discord_ids": ["42", "42", "43"]}).json()
        assert (data["processed"], data["succeeded"], data["failed"]) == (2, 1, 1)
        assert data["results"][0]["discord_id"] == "42" and "sk-egg-" not in str(data)
        user = a.get_discord_user("42")
        if action == "kick_delete":
            assert asyncio.run(b.peer.pull())
            for node in pair:
                assert node.get_discord_user("42") is None and node.get_discord_key("42") is None
            continue
        if action == "clear_risk":
            assert user["ua_flag_count"] == 0
        if action == "clear_penalties":
            assert user["penalty_stacks"] == 0 and not user["application_frozen"]
        if action == "reset_key":
            assert asyncio.run(b.peer.pull())
            assert b.get_discord_key("42")["key_value"] == a.get_discord_key("42")["key_value"] != key["key_value"]
        assert user["is_banned"] == (action == "ban")
        assert user["ban_reason"] == ("管理员批量封禁" if action == "ban" else "")
    assert asyncio.run(b.peer.pull())
    assert not b.get_key_by_value(key["key_value"])
    active = peak = 0
    async def reverify(*, client, store, discord_id, force):
        nonlocal active, peak
        assert force and store is a
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.005)
        active -= 1
        if discord_id == "7":
            raise RuntimeError("private diagnostic")
        return discord_auth.ReverifyOutcome(True, True)
    monkeypatch.setattr(gw, "_client", object())
    monkeypatch.setattr(discord_auth, "reverify_discord_user", reverify)
    result = c.post(path, json={"action": "reverify", "discord_ids": [str(i) for i in range(15)]}).json()
    assert result["succeeded"] == 14 and peak == 6 and "private diagnostic" not in str(result)


def test_rule_mode_version_and_bounded_leaf_delays(pair, monkeypatch):
    cfg, _ = mihomo_mgr.build_safe_mihomo_config(
        "mode: global\nproxies: [{name: leaf, type: http, server: example.org, port: 443}]\n")
    assert cfg["mode"] == "rule"
    active = peak = 0
    calls = []
    async def controller(request):
        nonlocal active, peak
        path = request.url.path
        if path == "/version":
            return httpx.Response(200, json={"version": "vv1.19.35"})
        if path == "/proxies":
            return httpx.Response(200, json={"proxies": {
                "group": {"type": "Selector", "all": ["leaf", "DIRECT", "inner", "leaf"]},
                "inner": {"type": "URLTest", "all": ["leaf"]+[f"leaf{i}" for i in range(305)]},
            }})
        if path.endswith("/delay"):
            calls.append(path.split("/")[-2])
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.001)
            active -= 1
            return httpx.Response(200, json={"delay": 42})
        return httpx.Response(200, json={})
    client = httpx.AsyncClient(transport=httpx.MockTransport(controller))
    monkeypatch.setattr(gw, "_client", client)
    assert asyncio.run(mihomo_mgr.get_mihomo_status(client))["version"] == "v1.19.35"
    data = admin().post(ROOT+"mihomo/test-delay", json={}).json()
    assert data["tested_count"] == len(data["delays"]) == len(calls) == 300
    assert data["delays"]["leaf"] == 42 and not {"DIRECT", "inner"}.intersection(calls)
    assert 16 < peak <= 32
    asyncio.run(client.aclose())


def test_beijing_clock_and_blacklist(pair):
    from datetime import datetime, timezone
    from gateway.zy import time_utils

    a, _ = pair
    for month, expected in ((1, "16:00"), (7, "15:00")):
        ts = datetime(2026, month, 9, 18, tzinfo=timezone.utc).timestamp()
        assert time_utils.bjt_date_key(ts) == f"2026-{month:02}-10"
        assert time_utils.bjt_now(ts).hour == 2
        assert time_utils.next_reset_bjt_hm(ts) == expected
        summary = a.get_dashboard_summary(now=ts)
        assert summary["reset_bjt_hm"] == expected
        assert summary["pt_date"] == f"2026-{month:02}-09"
    for day, expected in ((8, "15:00"), (1, "16:00")):
        ts = datetime(2026, 3 if day == 8 else 11, day, 9, tzinfo=timezone.utc).timestamp()
        assert time_utils.next_reset_bjt_hm(ts) == expected
    for did in ("101", "102", "103", "104"):
        a.issue_or_get_discord_key(discord_id=did, username=did)
        if did != "101":
            a.update_discord_user(did, {"is_banned": True, "ban_reason": "spam" if did != "104" else "other"})
    c = admin()
    data = c.get(ROOT+"model-security").json()
    assert data["ban_reason_counts"] == {"spam": 2, "other": 1}
    assert {u["discord_id"] for u in data["banned_users"]} == {"102", "103", "104"}
    assert "sk-egg-" not in str(data["banned_users"])
    overview = c.get(ROOT+"keys-overview").json()
    assert overview["counts"] == {"all": 4, "normal": 1, "risk": 0, "banned": 3, "expired": 0, "frozen": 0, "total_all": 4}
    assert overview["primary_roles"] == a.primary_roles()
    assert len(overview["discord_users"]) == 4
    for user in overview["discord_users"]:
        assert user["key_preview"].startswith("sk-egg-****") and a.get_discord_key(user["discord_id"])["key_value"] not in str(overview)
    for user in overview["discord_users"]:
        assert {"user_state", "primary_role", "avatar_url"} <= user.keys()
        assert user["user_state"] == ("normal" if user["discord_id"] == "101" else "banned")
    a.update_discord_user("103", {"is_banned": False})
    assert a.get_model_security_overview()["ban_reason_counts"] == {"spam": 1, "other": 1}
    portal = TestClient(gw.app, base_url="https://charity.example.org")
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session("101"))
    for path in ("gate", "status", "lottery"):
        response = portal.get("/api/portal/"+path)
        assert response.status_code == 200
        clock = response.json()
        assert clock["reset_bjt_hm"] == time_utils.next_reset_bjt_hm()
        assert clock["bjt_date"] == time_utils.bjt_date_key()
        assert clock["seconds_until_reset"] == clock["reset_in_seconds"]
        assert clock["pt_date"] == time_utils.pt_date_key()


def test_mihomo_discovery_order_cache_and_nested_delay(pair, monkeypatch):
    import os
    m = mihomo_mgr
    monkeypatch.setattr(m, "_DELAY_CACHE", {})
    path = m.mihomo_config_path()
    path.write_text("proxy-groups:\n- name: inner\n- name: main\n", encoding="utf-8")
    loads = []
    load = m.yaml.safe_load
    def counted(raw):
        loads.append(1)
        return load(raw)
    monkeypatch.setattr(m.yaml, "safe_load", counted)
    calls = []
    proxies = {
        "main": {"type": "Selector", "all": ["inner", "DIRECT", "REJECT"], "now": "inner"},
        "inner": {"type": "URLTest", "all": ["main", "a", "b", "a"], "now": "a"},
        "outside": {"type": "Shadowsocks"},
        "a": {"type": "Socks5", "history": [{"delay": 0}]},
    }
    def controller(req):
        name = req.url.path
        calls.append(name)
        if name == "/proxies":
            return httpx.Response(200, json={"proxies": proxies})
        if name.endswith("/delay"):
            assert req.url.params["timeout"] == "2200"
            return httpx.Response(500) if name == "/proxies/b/delay" else httpx.Response(200, json={"delay": 48})
        return httpx.Response(200, json={})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(controller)) as client:
            groups = {}
            timings = await m.test_nodes_delay(client, group_delays=groups)
            assert timings == {"outside": 48, "a": 48, "b": -1}
            assert groups == {"main": 48, "inner": 48}
            assert calls == ["/proxies", "/proxies/outside/delay", "/proxies/a/delay", "/proxies/b/delay"]
            assert await m.test_nodes_delay(client, group_name="main") == {"a": 48, "b": -1}
            for _ in range(2):
                status = await m.get_mihomo_status(client)
                assert [g["name"] for g in status["groups"]] == ["inner", "main"]
                assert status["groups"][1]["resolved_delay_ms"] == 48
                assert status["groups"][1]["candidates"][0]["delay_ms"] == 48
                assert status["groups"][0]["candidates"][2]["delay_ms"] == -1
            assert len(loads) == 1
            old = path.stat()
            path.write_text("proxy-groups:\n- name: main\n- name: inner\n", encoding="utf-8")
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns+1_000_000_000))
            proxies["a"]["history"] = [{"delay": 33}]
            status = await m.get_mihomo_status(client)
            assert status["groups"][0]["name"] == "main" and len(loads) == 2
            assert status["groups"][0]["resolved_delay_ms"] == 33
            proxies["a"]["history"] = []
            m._DELAY_CACHE["a"] = (time.time()-601, 48)
            assert (await m.get_mihomo_status(client))["groups"][0]["resolved_delay_ms"] == 0
            await m._write_and_reload_config(client, {"mode": "rule"}, [])
            assert not m._DELAY_CACHE
    asyncio.run(run())


def test_signed_mihomo_actions_and_nonblocking_admin_routes(pair, monkeypatch):
    a, b = pair
    calls = []
    monkeypatch.setattr(mihomo_mgr, "_DELAY_CACHE", {})
    async def select(client, name, *, group_name, **_kwargs):
        calls.append((name, group_name))
        return True, "selected"
    async def flush(client):
        calls.append("flush")
        return True, "closed"
    path = "/__zy/peer/mihomo-action"
    action = {"op": "select", "group": "main", "name": "云", "flush": True}
    async def run():
        client = a.peer.client
        assert (await client.post(path, json=action)).status_code == 404
        headers = peer_sync.signed_headers(a.peer.config, path, method="POST", body=b"{}")
        assert (await client.post(path, headers=headers, json=action)).status_code == 404
        assert not calls
        assert await a.peer.push_mihomo_action(action)
        assert calls == [("云", "main"), "flush"]
        assert b.get_setting("mihomo_selected_node") == "云"
        assert await b.peer.push_mihomo_action({"op": "delays", "delays": {"云": 28, "bad": -1}})
        assert mihomo_mgr._cached_delays() == {"云": 28, "bad": -1}
        assert not await a.peer.push_mihomo_action({"op": "delays", "delays": {"云": "bad"}})
        assert mihomo_mgr._cached_delays()["云"] == 28
    with monkeypatch.context() as peer_mocks:
        peer_mocks.setattr(mihomo_mgr, "select_mihomo_node", select)
        peer_mocks.setattr(mihomo_mgr, "close_all_connections", flush)
        asyncio.run(run())

    posted = []
    async def capture(payload):
        posted.append(payload)
        await asyncio.sleep(10)
    monkeypatch.setattr(a.peer, "push_mihomo_action", capture)
    def controller(req):
        if req.method == "GET" and req.url.path == "/configs":
            return httpx.Response(200, json={"mode": "rule"})
        if req.method == "GET" and req.url.path == "/rules":
            rules = []
            for rule in LAN_RULES + _google_rules("main"):
                kind, payload, proxy, *_ = rule.split(",")
                rules.append({"type": kind.replace("-", ""), "payload": payload, "proxy": proxy})
            return httpx.Response(200, json={"rules": rules})
        if req.url.path == "/proxies":
            return httpx.Response(200, json={"proxies": {"main": {"type": "Selector", "all": ["TW-1"], "now": "TW-1"}}})
        return httpx.Response(200, json={"delay": 15})
    client = httpx.AsyncClient(transport=httpx.MockTransport(controller))
    monkeypatch.setattr(gw, "_client", client)
    c = admin()
    selected = c.post(ROOT+"mihomo/select", json={"group": "main", "name": "TW-1", "flush_connections": True}).json()
    assert selected["ok"], selected
    result = c.post(ROOT+"mihomo/test-delay", json={}).json()
    assert result == {"ok": True, "delays": {"TW-1": 15}, "group_delays": {"main": 15}, "tested_count": 1}
    assert posted == [{**action, "name": "TW-1"}, {"op": "delays", "delays": {"TW-1": 15}}]
    asyncio.run(client.aclose())


def test_cross_node_stateless_sync_token_and_retry_resilience(pair, monkeypatch):
    from gateway.zy import local_login_script

    a, b = pair
    monkeypatch.setattr(local_login_script, "_BURNED_NONCES", {})

    # 1. Issued on Node A, pushed to Node B across Cloudflare load balancer -> succeeds (no false 401!)
    monkeypatch.setattr(db, "_GLOBAL_STORE", a)
    tok = local_login_script.issue_sync_token(name_prefix="ProPool")["token"]
    public = a.get_setting("public_base_url")
    ps1 = local_login_script.render_windows_ps1(gateway_url=public, sync_token=tok)
    assert "Network.getCookies" in ps1 and "Storage.getCookies" in ps1 and "next_sync_token" in ps1

    # Switch active store to sister Node B (simulating cross-node POST)
    monkeypatch.setattr(db, "_GLOBAL_STORE", b)
    monkeypatch.setattr(local_login_script, "_BURNED_NONCES", {})

    attempt = 0

    def upstream_handler(req):
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            # First push fails upstream (e.g. cookies not ready / 400) -> MUST NOT burn token!
            return httpx.Response(400, json={"detail": "cookies incomplete", "imported_count": 0})
        return httpx.Response(200, json={"imported_count": 1, "accounts": [{"name": "ProPool-1", "email": "u@g.co", "tier": "pro"}]})

    uclient = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))
    monkeypatch.setattr(gw, "_client", uclient)
    c = TestClient(gw.app, base_url=public, headers={"X-Zy-Sync-Token": tok})
    path = "/api/portal/account-sync"
    r_fail = c.post(path, json={"cookies": "[{}]"})
    assert r_fail.status_code == 400

    # Retry with the EXACT SAME token succeeds because failed import didn't burn it!
    r_ok = c.post(path, json={"cookies": "[{\"name\":\"SID\"}]"})
    assert r_ok.status_code == 200
    body_ok = r_ok.json()
    assert body_ok["imported_count"] == 1
    assert body_ok["next_sync_token"].startswith("zysync_")

    # Multi-account reuse: replaying the SAME 2h sync_token for a 2nd account succeeds without 401!
    r_second = c.post(
        path, json={"cookies": "[{\"name\":\"SID\"}]", "email": "u2@g.co", "auth_user": "0"},
    )
    assert r_second.status_code == 200
    assert local_login_script.consume_sync_token(body_ok["next_sync_token"], burn=False, store=b) is not None

    # Revoking admin_sync_ver immediately invalidates previously downloaded .bat tokens
    local_login_script.revoke_all_sync_tokens(b)
    r_revoked = c.post(path, json={"cookies": "[{\"name\":\"SID\"}]"})
    assert r_revoked.status_code == 404 and r_revoked.content == b'{"error":"not found"}'
    assert attempt == 3
    asyncio.run(uclient.aclose())


def test_seven_day_ban_appeals_and_permanent_oauth_denial(pair):
    a, _ = pair
    c = admin()
    did = "77001"
    origin = "https://charity.example.org"
    portal = TestClient(gw.app, base_url=origin, headers={"Origin": origin})
    for count, decision in enumerate(("unban", "reject", "reject", "reject")):
        user, key = a.issue_or_get_discord_key(discord_id=did, username="member")
        session = discord_auth.issue_portal_session(did, session_ver=user["session_ver"])
        portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, session)
        banned = a.update_discord_user(did, {"is_banned": True, "ban_reason": "spam"})
        assert banned["ban_expires_at"] - banned["banned_at"] == 7 * 86400
        assert not a.get_discord_key(did)["enabled"]
        appeal = portal.post("/api/portal/appeals", json={"reason": "请复核本次封禁记录"}).json()
        assert appeal["appeal_type"] == "ban"
        path = ROOT + f"appeals/{appeal['appeal_id']}/resolve"
        assert c.post(path, json={"decision": decision}).status_code == 200
        if decision == "unban":
            restored = a.get_discord_key(did)
            assert not a.get_discord_user(did)["is_banned"]
            assert restored["enabled"] and restored["key_value"] == key["key_value"]
        else:
            assert a.get_discord_user(did) is None and a.get_discord_key(did) is None
        standing = a.get_standing(did)
        assert standing["ban_count"] == count and standing["permanent_banned"] == int(count == 3)

    a.set_settings({"discord_client_id": "test-id", "discord_client_secret": "test-secret"})

    async def login():
        def discord(req):
            return httpx.Response(200, json={"access_token": "mock"} if req.method == "POST" else {"id": did})
        async with httpx.AsyncClient(transport=httpx.MockTransport(discord)) as client:
            return await discord_auth.complete_discord_oauth_detailed(
                client=client, store=a, code="mock", redirect_uri=origin+"/auth/discord/callback")

    result = asyncio.run(login())
    assert not result.ok and result.reason_code == "permanent_banned"
    assert a.get_discord_user(did) is None and a.get_discord_key(did) is None


def test_tick_rotates_failed_settlements_while_probing_for_failover(pair, monkeypatch):
    standby, _ = pair
    peer = standby.peer
    limit = peer_sync._TICK_RETRY_LIMIT
    ids = [f"lease-{i:03}" for i in range(2 * limit + 1)]
    with closing(standby._connect()) as conn, conn:
        conn.executemany("INSERT INTO pending_settlements VALUES(?,json_object('lease_id',?))",
                         [(key, key) for key in ids])
    attempts = []

    async def unavailable():
        raise httpx.ConnectTimeout("offline")

    async def fail(payload):
        attempts.append(payload["lease_id"])
        raise TimeoutError

    monkeypatch.setattr(peer, "fetch_remote_telemetry", unavailable)
    monkeypatch.setattr(peer, "_deliver", fail)
    monkeypatch.setattr(standby, "tick_lottery_and_audits", lambda **kw: None)
    now = time.time()
    for i in range(3):
        asyncio.run(peer.tick(now=now + 10 * i))
        assert peer.primary_failures == i + 1
        assert len(attempts) == (i + 1) * limit
    assert peer.tunnel_state == "failover"
    assert attempts == ids + ids[:limit - 1]
    assert peer.pending_lease_ids() == set(ids)


def test_tick_deadline_advances_past_blocked_delivery_and_releases_lock(pair, monkeypatch):
    standby, _ = pair
    peer = standby.peer
    for key in ("a", "b"):
        peer._enqueue(dict(lease_id=key, state="committed"))
    attempts = []
    started = asyncio.Event()

    async def deliver(payload):
        attempts.append(payload["lease_id"])
        if len(attempts) == 1:
            started.set()
            await asyncio.Event().wait()

    async def run():
        async with asyncio.timeout(1):
            tick = asyncio.create_task(peer.tick())
            await started.wait()
            await peer.retry_settlements()  # A concurrent pass must skip the busy queue.
            await tick
            assert attempts == ["a"]
            assert peer.pending_lease_ids() == {"a", "b"}
            await peer.tick()
            assert attempts == ["a", "b", "a"]

    assert 0 < peer_sync._TICK_RETRY_SECONDS <= 3.0
    monkeypatch.setattr(peer_sync, "_TICK_RETRY_SECONDS", 0.1)
    monkeypatch.setattr(peer, "_deliver", deliver)
    monkeypatch.setattr(standby, "tick_lottery_and_audits", lambda **kw: None)
    asyncio.run(run())


def test_cluster_health_and_manual_handoff(pair, monkeypatch):
    a, b = pair
    sg, hk = a.peer, b.peer

    def desired(peer):
        return (peer.root / "pids/tunnel.desired").read_text()

    now = time.time()
    asyncio.run(hk.check_primary(now=now))
    asyncio.run(sg.check_primary(now=now))
    assert sg.designated_primary() == hk.designated_primary() == "node-hk"
    assert desired(hk) == "active" and desired(sg) == "standby"
    assert hk.status()["is_primary"] and sg.status()["mode"] == "primary_standby"
    assert asyncio.run(sg.client.post("/__zy/peer/cluster-changed")).status_code == 404
    async def unavailable():
        raise httpx.ConnectTimeout("offline")
    with monkeypatch.context() as ctx:
        ctx.setattr(sg, "fetch_remote_telemetry", unavailable)
        for seconds, count in ((10, 1), (12, 1), (20, 2), (30, 3)):
            asyncio.run(sg.check_primary(now=now+seconds))
            assert sg.primary_failures == count
            assert desired(sg) == ("failover" if count == 3 else "standby")
    assert sg.status()["failover_active"]
    restarted = peer_sync.PeerSync(a, sg.root, sg.config)
    restarted.evaluate_tunnel()
    assert restarted.status()["failover_active"] and desired(restarted) == "failover"
    asyncio.run(sg.check_primary(now=now+40))
    assert desired(sg) == "standby" and sg.primary_failures == 0

    endpoint = ROOT+"cluster/primary"
    assert TestClient(gw.app, base_url="https://"+HOST).post(endpoint, json={"node_id": "node-sg"}).status_code == 401
    c = admin()
    assert c.post(endpoint, json={"node_id": "unknown"}).status_code == 400
    switched = c.post(endpoint, json={"node_id": "node-sg"}).json()
    assert switched["ok"] and switched["peer_sync"]["is_primary"]
    assert hk.designated_primary() == sg.designated_primary() == "node-sg"
    assert desired(sg) == desired(hk) == "active"
    assert hk._standby_grace_until > time.time()
    hk.evaluate_tunnel(now=hk._standby_grace_until+0.01)
    assert desired(hk) == "standby"
    status = c.get(ROOT+"overview").json()["nodes"]
    assert status[0]["is_primary"] and status[0]["node_id"] == "node-sg"
    assert c.post(endpoint, json={"node_id": "node-hk"}).json()["ok"]
    assert desired(hk) == desired(sg) == "active"
    sg.evaluate_tunnel(now=sg._standby_grace_until+0.01)
    assert desired(sg) == "standby"
    assert hk.status()["is_primary"]


def test_cluster_change_notification_and_standby_health(pair, monkeypatch):
    a, b = pair
    a.set_settings({"test_notice": "first"})
    assert asyncio.run(a.peer.notify_peer_changed())
    a.set_settings({"test_notice": "second"})
    assert asyncio.run(a.peer.notify_peer_changed())
    assert b.get_setting("test_notice") == "second"
    a.peer.evaluate_tunnel(True)
    monkeypatch.setattr(vps_monitor, "get_data_dir", lambda: a.peer.root)
    monkeypatch.setattr(vps_monitor, "_proc_running", lambda _: False)

    async def health():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))) as client:
            return await vps_monitor.check_services_health(client, upstream_url="https://example.org",
                                                           mihomo_api_url="https://example.org")
    assert asyncio.run(health())["cloudflared"] == {
        "online": True, "standby": True, "detail": "热备待命（主站失联自动接管）"}
    a.peer._write_tunnel_desired("failover")
    assert not asyncio.run(health())["cloudflared"]["online"]


def test_rolling_telemetry_cache_live_minute_and_quota(pair, monkeypatch):
    a, b = pair
    now = time.time()
    minute = int(now//60)*60 - 60
    for offset, cpu in [(0, 2.5), (5, 38.5)]:
        a.record_vps_metrics_sample("node-sg", {"cpu_percent": cpu, "cpu_quota_percent": 125,
            "mem_used_mb": 200+offset, "mem_percent": 15+offset, "net_rx_kbps": 100+offset,
            "net_tx_kbps": 300+offset}, now=minute+offset)
    b.record_vps_metrics_sample("node-hk", {"cpu_percent": 40}, now=minute)
    b.peer.merge(a.peer.snapshot())
    history = b.query_vps_metrics_history("1h", now=minute+10)
    assert history["quota_map"] == {"node-sg": 125, "node-hk": 100}
    row, = history["series"]["node-sg"]
    assert (row["cpu_percent"], row["mem_used_mb"], row["mem_percent"]) == (38.5, 205, 20)
    assert (row["net_rx_kbps"], row["net_tx_kbps"]) == (105, 305)
    calls = []
    def collect():
        calls.append(1)
        return {"cpu_percent": len(calls)*10, "cpu_quota_percent": 125, "load_avg": [1.0]}
    monkeypatch.setattr(vps_monitor, "ensure_sampler_started", lambda: None)
    monkeypatch.setattr(vps_monitor, "_collect_vps_metrics", collect)
    monkeypatch.setattr(vps_monitor, "_LATEST_SNAPSHOT", None)
    first = vps_monitor.get_vps_metrics()
    first["load_avg"].clear()
    first["cpu_percent"] = -1
    assert vps_monitor.get_vps_metrics()["load_avg"] == [1.0]
    assert vps_monitor.get_vps_metrics()["cpu_percent"] == 10
    assert len(calls) == 1
    monkeypatch.setattr(vps_monitor, "_LATEST_SNAPSHOT", (now-10, first))
    assert vps_monitor.get_vps_metrics()["cpu_percent"] == 20
    assert len(calls) == 2
    c = admin()
    assert c.get(ROOT+"overview").json()["vps"]["cpu_percent"] == 20
    current = c.get(ROOT+"vps/history?range=1h").json()
    assert current["quota_map"]["node-sg"] == 125
    assert current["series"]["node-sg"][-1]["cpu_percent"] == 20
    monkeypatch.setattr(vps_monitor, "_LATEST_SNAPSHOT", (time.time(), {
        "cpu_percent": 35, "cpu_quota_percent": 125}))
    updated = c.get(ROOT+"vps/history?range=1h").json()
    assert updated["series"]["node-sg"][-1]["cpu_percent"] == 35
    assert c.get(ROOT+"overview").json()["vps"]["cpu_percent"] == 35


def test_v23_standing_clock_archive_and_portal(pair):
    store, peer = pair
    did = "123456789012345678"
    store.issue_or_get_discord_key(discord_id=did, username="tester", avatar="b"*32, roles=["7"])
    client = admin()
    for _ in range(5):
        data = client.post(ROOT+"security/penalties/batch", json=dict(targets=["@tester"], action="add_debuff"))
        assert data.json()["succeeded"] == 1
    ledger = store.get_standing(did)
    assert ledger["penalty_stacks"] == 4 and ledger["freeze_source"] == "auto_stacks"
    portal = TestClient(gw.app, base_url="https://charity.example.org")
    portal.cookies.set(discord_auth.PORTAL_COOKIE_NAME, discord_auth.issue_portal_session(did))
    me = portal.get("/api/portal/me")
    assert me.status_code == 200
    assert_private(me.json())
    user = me.json()["user"]
    assert user["display_name"] == "tester"
    assert user["avatar_url"] == "/api/portal/avatar/" + "b" * 32
    assert {"discord_id", "username", "avatar", "handle", "sub_label", "member_ref"}.isdisjoint(user)
    assert me.json()["standing_notice"]["penalty_cap"] == 4
    assert portal.get("/api/portal/lottery/state").status_code == 200
    base = ledger["last_violation_at"]
    for hours, stacks in ((71, 4), (72, 3), (72, 3), (96, 2)):
        store.tick_lottery_and_audits(now=base + hours*3600)
        current = store.get_standing(did)
        assert current["penalty_stacks"] == stacks
        assert bool(current["application_frozen"]) == (stacks >= 3)
    store.update_discord_user(did, {"application_frozen": True})
    store.tick_lottery_and_audits(now=base + 120*3600)
    assert store.get_standing(did)["freeze_source"] == "admin_manual"
    store.tick_lottery_and_audits(now=base + 8*86400)
    assert store.get_discord_user(did) is not None
    assert store.kick_delete(did, reason="guild_revoked", now=base + 8*86400)
    assert store.get_discord_user(did) is None
    assert asyncio.run(peer.peer.pull())
    for node in pair:
        row, = node.keys_overview(state="expired", role_id="7", q="@tester")["items"]
        assert row["is_expired_archived"] and row["avatar_url"].endswith("b"*32)
        assert not node.get_discord_user(did)
        assert resolve(node, "TESTER") == resolve(node, member_token(did)) == did
        required = [dict(role_id="8", name="Verified", priority=1, access="whitelist")]
        node.save_role_gate({"roles": required})
        assert node.keys_overview(state="expired")["items"][0]["member_ref"] == "@tester"


def test_orphan_refund_cross_generation_and_compensation_consumption(pair):
    standby, store = pair
    did, bid = "246813579123456789", "pg-gemini-4-carbon"
    _, key = store.issue_or_get_discord_key(discord_id=did, username="tester")
    sample_capacity(store)
    ts = time.time()
    original = store.grant_direct_ticket(did, bid, 1, now=ts, duration_minutes=60)

    def reserve(budget):
        decision = store.acquire_quota_slot(key["key_value"], bid, check_rpm=False, _budget=budget, now=ts)
        assert decision.allowed, decision.message
        return decision.reservation

    orphan = reserve((1, 0))
    store.settle_lease(orphan.lease_id, "orphaned_locked")
    manual = store.grant_direct_ticket(did, bid, 5, now=ts, duration_minutes=3000)
    assert manual["id"] == original["id"]
    stale = store.peer.snapshot()
    standby.peer.merge(stale)
    assert store.refund_orphaned_locked_leases(now=ts) == 1
    assert store.refund_orphaned_locked_leases(now=ts+10) == 0
    corrected, = [r for r in store.peer.snapshot()["quota_grants"] if r["window_idx"] == 0]
    standby.peer.merge({"quota_grants": [dict(corrected, updated_at=ts+1)]})
    standby.peer.merge(store.peer.snapshot())
    stale["quota_grants"][0]["updated_at"] = ts+2
    standby.peer.merge(stale)
    for node in pair:
        with closing(node._connect()) as conn:
            comp, replacement = node.active_grants(conn, ts, did)
            entry, = conn.execute("SELECT * FROM quota_lease_refunds")
            assert (replacement["window_idx"], replacement["grant_gen"], replacement["granted_quota"],
                    replacement["orphaned_locked_quota"], replacement["expires_at"]) == (0, 2, 5, 0, manual["expires_at"])
            assert comp["window_idx"] < 0 and comp["pt_date"] == db.pt_date_key(ts)
            assert (comp["expires_at"], comp["granted_quota"], comp["audit_status"]) == (ts+86400, 1, "exempt_manual")
            assert (entry["resolution"], entry["comp_natural_key"]) == ("compensated_24h", node.grant_key(comp))

    status = store.get_portal_lottery_state(did, now=ts)["my_status"]
    assert status["active_grant"]["label_bjt"] == status["latest_win_notice"]["label_bjt"] == "系统退票补偿"
    store.grant_direct_ticket(did, bid, 4, now=ts, duration_minutes=3000)
    large = reserve((60001, 0))
    assert large.grant_id == manual["id"] and large.reserve_cost == 2
    store.commit_quota_slot(large, total_tokens=80001)
    small = reserve((1, 0))
    assert small.grant_id == comp["id"] and small.reserve_cost == 1
    store.commit_quota_slot(small)
    with closing(store._connect()) as conn:
        assert [tuple(r) for r in conn.execute("SELECT status,used_valid FROM quota_grants ORDER BY id")] == [
            ("active", 2), ("exhausted", 1)]


def test_standby_lists_primary_devices_and_revokes_exact_group(pair, monkeypatch):
    standby, primary = pair
    assert primary.peer.is_auth_primary() and not standby.peer.is_auth_primary()
    client = admin()
    root = ROOT + "auth/"
    monkeypatch.setattr(db, "_GLOBAL_STORE", primary)
    other = admin()
    target = other.get(root+"config").json()["devices"][0]
    monkeypatch.setattr(db, "_GLOBAL_STORE", standby)
    cfg = client.get(root+"config").json()
    assert cfg["devices"][1] == dict(target, is_current=False)
    response = client.post(root+"devices/revoke", json={"mode": "single", "device_id": target["device_id"]})
    assert response.json() == {"ok": True, "success": True, "revoked_count": 1, "devices": cfg["devices"][:1]}
    assert other.get(root+"session").status_code == 401
    assert client.get(root+"session").status_code == 200
    for store in pair:
        assert int(store.get_setting("admin_sessions_ver")) == cfg["trusted_sessions_ver"]
        rows = store.peer.admin_snapshot()["admin_unlock_leases"]
        assert sorted(r["revoked_reason"] for r in rows) == ["", "device_revoked"]
    response = client.post(root+"devices/revoke", json={"mode": "all"})
    assert response.json()["admin_locked"] and "gw_admin" not in client.cookies
    for store in pair:
        assert int(store.get_setting("admin_sessions_ver")) == cfg["trusted_sessions_ver"] + 1
        assert store.list_active_admin_devices("") == []


def test_merge_lease_metadata_trust_and_revocation(pair):
    standby, primary = pair
    initial = primary.create_admin_unlock_lease(1, browser_bind_hash="shared", source="password",
                                                device_label="Mac · Safari", ip_masked="192.0.2.*")
    standby.peer.merge(primary.peer.admin_snapshot())
    def send(**values):
        snapshot = primary.peer.admin_snapshot()
        snapshot["admin_unlock_leases"] = [dict(initial, **values)]
        standby.peer.merge(snapshot)
        return standby.get_admin_unlock_lease(initial["lease_id"])
    newer = initial["updated_at"] + 10
    updated = send(updated_at=newer, last_active_at=newer, expires_at=newer+30*86400,
                   trusted=1, device_label="Mac · Chrome", ip_masked="")
    assert updated["trusted"] == 1 and updated["expires_at"] == newer + 30*86400
    assert updated["device_label"] == "Mac · Chrome" and updated["ip_masked"] == initial["ip_masked"]
    assert send(ip_masked="203.0.113.*") == updated
    assert send(write_epoch=initial["write_epoch"]+1, updated_at=newer+1) == updated
    legacy = primary.peer.admin_snapshot()
    for key in ("trusted", "device_label", "ip_masked"):
        legacy["admin_unlock_leases"][0].pop(key)
    standby.peer.merge(legacy)
    assert standby.get_admin_unlock_lease(initial["lease_id"]) == updated
    revoked = send(revoked_at=newer-1, revoked_reason="device_revoked")
    assert revoked["revoked_at"] and revoked["revoked_reason"] == "device_revoked"
    assert send(updated_at=newer+100) == revoked
