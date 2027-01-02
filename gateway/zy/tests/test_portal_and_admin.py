"""Tests for Discord OAuth2 community verification, SillyTavern portal, Mihomo config hardening, and migration archive."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
import uuid
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import Request
from fastapi.testclient import TestClient

_GATEWAY_DIR = Path(__file__).resolve().parents[2]
if str(_GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(_GATEWAY_DIR))

from gateway.test_token_logs import ADMIN_HOST, MODEL, _lease_login, _tmp_path  # noqa: E402
from gateway import gateway as gw  # noqa: E402
from gateway.zy import backup_mgr, db as zy_db, discord_auth, mihomo_mgr, vps_monitor  # noqa: E402


class _FakeDiscordHttpClient:
    def __init__(self, guilds: list[dict[str, str]]) -> None:
        self.guilds = guilds

    async def post(self, url: str, **kwargs) -> httpx.Response:
        return httpx.Response(
            200,
            json={"access_token": "tok_abc", "token_type": "Bearer"},
            request=httpx.Request("POST", url),
        )

    async def get(self, url: str, **kwargs) -> httpx.Response:
        if url.endswith("/users/@me"):
            return httpx.Response(
                200,
                json={"id": "777888", "username": "egg_fan", "global_name": "发蛋群友"},
                request=httpx.Request("GET", url),
            )
        if url.endswith("/users/@me/guilds"):
            return httpx.Response(
                200,
                json=self.guilds,
                request=httpx.Request("GET", url),
            )
        return httpx.Response(404, request=httpx.Request("GET", url))


def test_discord_oauth_guild_member_pass_and_reject(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    store.set_settings(
        {
            "discord_client_id": "cid_123",
            "discord_client_secret": "csec_456",
            "discord_allowed_guild_ids": "111222333",
            "discord_guild_name": "类脑服务器",
        }
    )

    # Not in target guild -> rejected
    fake_out = _FakeDiscordHttpClient(guilds=[{"id": "999999", "name": "Other"}])
    ok1, msg1, _, key1 = asyncio.run(
        discord_auth.complete_discord_oauth(
            client=fake_out,  # type: ignore[arg-type]
            store=store,
            code="code1",
            redirect_uri="https://egg.example.com/auth/discord/callback",
        )
    )
    assert ok1 is False and key1 is None and "类脑服务器" in msg1

    # In target guild -> approved & issued 1 personal sk-egg- key
    fake_in = _FakeDiscordHttpClient(guilds=[{"id": "111222333", "name": "类脑"}])
    ok2, _, user2, key2 = asyncio.run(
        discord_auth.complete_discord_oauth(
            client=fake_in,  # type: ignore[arg-type]
            store=store,
            code="code2",
            redirect_uri="https://egg.example.com/auth/discord/callback",
        )
    )
    assert ok2 is True and user2 is not None and key2 is not None
    assert key2["key_value"].startswith("sk-egg-")


def test_azure_hk_startup_purge_preserves_offline_nodes(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEWAY_PEER_URL", "")
    monkeypatch.setenv("GATEWAY_PEER_SECRET", "")
    path = tmp_path / "gateway" / "egg_relay.db"
    marker = "v304_purged_azure_hk"
    now = 7200 * 240000

    def start(node):
        monkeypatch.setenv("GATEWAY_NODE_ID", node)
        return zy_db.ZyStore(path, data_dir=tmp_path)

    hk = start("azure-hk")
    assert not hk.get_setting(marker, "")
    active = {"azure-jp", "altare-sg"}
    for node in active | {"azure-hk"}:
        for age in (7 * 86400 - 60, 3 * 86400, 86400 + 60):
            hk.record_vps_metrics_sample(node, {"cpu_percent": 42}, ts=now-age, now=now)
    assert set(hk.query_vps_metrics_history("7d", now=now)["series"]) == active | {"azure-hk"}

    for local in ("azure-jp", "altare-sg"):
        store = start(local)
        assert store.get_setting(marker) == "1"
        with closing(store._connect()) as conn:
            retired, = conn.execute("SELECT * FROM peer_tombstones WHERE entity_type='retired_vps_node'")
            assert retired["entity_key"] == "azure-hk" and retired["origin_node"] == "azure-jp"
            assert retired["deleted_at"] > 0
            counts = dict(conn.execute("SELECT node_id, COUNT(*) FROM vps_metrics_history GROUP BY node_id"))
            assert counts == {"azure-jp": 3, "altare-sg": 3}
        history = store.query_vps_metrics_history("7d", now=now)
        assert set(history["series"]) == set(history["quota_map"]) == active
        assert all(len(points) == 3 for points in history["series"].values())


def test_portal_sillytavern_only_and_mihomo_hardening_and_migration(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    store = zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    _, key_row = store.issue_or_get_discord_key(
        discord_id="555111", username="st_user", global_name="酒馆玩家", guild_id="111222333"
    )

    with TestClient(gw.app) as client:
        r_portal = client.get("/portal")
        assert r_portal.status_code == 200
        assert "酒馆接入" in r_portal.text
        assert "Cherry Studio" not in r_portal.text
        assert "ChatBox" not in r_portal.text

        # Gate-first: unauthenticated status & me return 401, public lookup-key is retired (410)
        assert client.get("/api/portal/status").status_code == 401
        r_me_unauth = client.get("/api/portal/me")
        assert r_me_unauth.status_code == 401
        assert r_me_unauth.json()["gate"]["site_title"] == "雲猫小锅饭"
        r_lk = client.post("/api/portal/lookup-key", json={"key": key_row["key_value"]})
        assert r_lk.status_code == 410

        # Authenticated session can access /api/portal/status and /api/portal/me
        sess_cookie = discord_auth.issue_portal_session("555111", session_ver=1)
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, sess_cookie)
        r_st = client.get("/api/portal/status")
        assert r_st.status_code == 200
        body = r_st.json()
        assert [b["id"] for b in body["buckets"]] == [
            "pg-gemini-4-carbon",
            "pg-gemini-4-neon",
            "pg-gemini-helium",
        ]

    # Mihomo Clash YAML sanitization MUST force bind-address=127.0.0.1 and allow-lan=False
    sample_clash = """
mixed-port: 9999
allow-lan: true
proxies:
  - name: "US-Clean-01"
    type: ss
    server: 1.2.3.4
    port: 443
    cipher: aes-128-gcm
    password: secret
  - name: "JP-Clean-02"
    type: vmess
    server: 5.6.7.8
    port: 443
    uuid: 00000000-0000-0000-0000-000000000000
    alterId: 0
    cipher: auto
"""
    safe_cfg, names = mihomo_mgr.build_safe_mihomo_config(sample_clash)
    assert safe_cfg["allow-lan"] is False
    assert safe_cfg["bind-address"] == "127.0.0.1"
    assert safe_cfg["external-controller"] == "127.0.0.1:9090"
    assert names == ["US-Clean-01", "JP-Clean-02"]
    assert safe_cfg["proxy-groups"][0]["proxies"] == ["REJECT"]
    assert "DOMAIN-SUFFIX,aistudio.google.com,REJECT" in safe_cfg["rules"]

    # VPS telemetry returns valid metrics dict
    metrics = vps_monitor.get_vps_metrics()
    assert metrics["cpu_cores"] >= 1
    assert metrics["mem_total_mb"] > 0

    # Migration tar.gz round-trip export & import
    tar_bytes = backup_mgr.export_migration_tar_bytes(store)
    assert len(tar_bytes) > 200

    # Simulate migrating to a brand-new VPS data dir!
    new_data = tmp_path / "new_vps_data"
    monkeypatch.setenv("EGG_DATA_DIR", str(new_data))
    res = backup_mgr.import_migration_tar_bytes(tar_bytes)
    assert res["ok"] is True
    migrated_store = zy_db.ZyStore(new_data / "gateway" / "egg_relay.db")
    assert migrated_store.get_key_by_value(key_row["key_value"]) is not None
    assert migrated_store.get_discord_user("555111") is not None


def test_portal_records_include_compensation_and_manual_grants(tmp_path: Path) -> None:
    store = zy_db.ZyStore(tmp_path / "egg_relay.db", data_dir=tmp_path)
    with closing(store._connect()) as conn, conn:
        conn.executemany("""INSERT INTO quota_grants
            (pt_date,window_idx,discord_id,bucket_id,granted_quota,status)
            VALUES ('2026-12-01',?,'42','pg-gemini-4-carbon',2,'active')""", [(-3,), (0,), (1,)])
    history = store.get_portal_user_records("42")["lottery_history"]
    assert sorted((r["window_idx"], r["status"], r["note"]) for r in history) == [
        (-3, "direct", "系统退票补偿"), (0, "direct", "管理员直发")]


def test_local_login_sync_token_and_bat_generation() -> None:
    from gateway.zy import local_login_script

    tok = local_login_script.issue_sync_token(ttl_seconds=600, name_prefix="MyPro")
    assert tok["token"].startswith("zysync_")
    bat = local_login_script.render_windows_bat(
        gateway_url="http://127.0.0.1:3001",
        sync_token=tok["token"],
        name_prefix="MyPro",
    )
    assert "-EncodedCommand" not in bat
    assert "::B64:" in bat
    assert max(len(line) for line in bat.splitlines()) <= 200
    assert local_login_script.consume_sync_token(tok["token"], burn=False) is not None
    assert local_login_script.consume_sync_token(tok["token"], burn=True) is not None
    assert local_login_script.consume_sync_token(tok["token"], burn=True) is None


def test_unified_pale_teal_theme_and_three_mode_switcher() -> None:
    import re
    from gateway.zy.admin_zy_ui import ADMIN_ZY_HTML
    from gateway.zy.portal_ui import PORTAL_HTML
    from gateway.zy.ui_theme import LOGIN_ZY_HTML

    for name, html_doc in (("portal", PORTAL_HTML), ("admin", ADMIN_ZY_HTML), ("login", LOGIN_ZY_HTML)):
        for tok in ("__THEME_", "__FAVICON_", "__BRAND_", "__SLEEPY_", "__GUARD_", "__CAT_IMG_URL__"):
            assert tok not in html_doc, f"Unreplaced placeholder {tok} in {name}"
        assert ("雲猫小锅饭" in html_doc or "雲妈小锅饭" in html_doc), f"Missing brand name in {name}"
        assert 'rel="icon" type="image/png" href="data:image/png;base64,' in html_doc, f"Missing cat favicon in {name}"
        assert "cat-img" in html_doc and "data:image/png;base64," in html_doc, f"Missing cat mascot image in {name}"
        assert "--primary: #149688;" in html_doc
        assert "--primary: #63d8c8;" in html_doc
        modes = set(re.findall(r'data-theme-set="([^"]+)"', html_doc))
        assert modes == {"light", "dark"}, f"{name} theme modes mismatch: {modes}"
        assert "浅色" in html_doc and "深色" in html_doc
        assert "跟随系统" not in html_doc
        assert "500G" not in html_doc

    # The accounts console replaces the retired upstream links and CRUD endpoint.
    assert "/__zy/admin/accounts" in ADMIN_ZY_HTML
    assert "/upstream/" not in ADMIN_ZY_HTML
    assert "上游原版高级页" not in ADMIN_ZY_HTML
    assert "/__zy/admin/upstreams" not in ADMIN_ZY_HTML


def test_flclash_subscription_userinfo_providers_and_yaml_import(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))

    # 1. Subscription-Userinfo traffic quota & expiry parsing (any arbitrary cap, never hardcoded 500G)
    uinfo = mihomo_mgr.parse_subscription_userinfo(
        "upload=1073741824; download=4294967296; total=214748364800; expire=1893456000"
    )
    assert uinfo["has_quota"] is True
    assert uinfo["used"] == 5368709120
    assert uinfo["total"] == 214748364800
    assert uinfo["remaining"] == 214748364800 - 5368709120
    assert uinfo["used_pct"] == 2.5
    assert uinfo["expire"] == 1893456000

    # 2. FlClash proxy-providers + Hysteria2/VLESS hardened 127.0.0.1 config generation
    flclash_yaml = """
mixed-port: 7899
allow-lan: true
proxy-providers:
  MyAirport:
    type: http
    url: https://sub.example.com/flclash.yaml
    path: /etc/passwd
    interval: 1800
proxies:
  - name: "SG-Hy2-01"
    type: hysteria2
    server: sg.example.com
    port: 443
    password: secret
  - { name: "TW-住宅-01", type: vless, server: tw.example.com, port: 443, uuid: "111" }
"""
    cfg, names = mihomo_mgr.build_safe_mihomo_config(flclash_yaml)
    assert cfg["allow-lan"] is False
    assert cfg["bind-address"] == "127.0.0.1"
    assert cfg["unified-delay"] is True
    assert names == ["SG-Hy2-01", "TW-住宅-01"]
    assert cfg["proxy-providers"]["MyAirport"]["path"] == "./providers/MyAirport.yaml"
    primary = cfg["proxy-groups"][0]
    assert primary["proxies"] == ["TW-住宅-01"] and "use" not in primary
    assert f"DOMAIN-SUFFIX,googleapis.com,{primary['name']}" in cfg["rules"]


def test_cgroup_v2_cpu_and_memory_container_isolation(tmp_path: Path) -> None:
    cg = tmp_path / "cgroup"
    cg.mkdir()
    (cg / "cpu.max").write_text("125000 100000\n", encoding="utf-8")
    (cg / "cpu.stat").write_text("usage_usec 1028953139\nuser_usec 558141907\n", encoding="utf-8")
    (cg / "memory.max").write_text("4294967296\n", encoding="utf-8")
    (cg / "memory.current").write_text("1508741120\n", encoding="utf-8")
    (cg / "memory.stat").write_text("anon 186613760\ninactive_file 1065328640\n", encoding="utf-8")

    assert vps_monitor.read_cgroup_cpu_quota_cores(cg) == 1.25
    assert vps_monitor.read_cgroup_cpu_usage_ns(cg) == 1028953139000
    mem = vps_monitor.read_cgroup_memory_bytes(cg)
    assert mem is not None
    used_b, limit_b = mem
    assert limit_b == 4294967296
    assert used_b == 1508741120 - 1065328640  # ~422 MB working set instead of 177 GB host RAM


def test_ssh_sso_single_use_ticket_login(tmp_path: Path, monkeypatch) -> None:
    import secrets as _sec
    import time as _time

    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    zy_db.reset_store_for_test(tmp_path / "data" / "gateway" / "egg_relay.db")
    t_path = zy_db.default_db_path().parent / ".ssh_sso_ticket.json"
    ticket = _sec.token_urlsafe(32)
    t_path.write_text(json.dumps({"ticket": ticket, "exp": _time.time() + 45}), encoding="utf-8")

    with TestClient(gw.app) as client:
        # 1st use succeeds, sets gw_admin cookie, and redirects straight to /admin
        r1 = client.get(f"/__zy/admin/ssh-sso?t={ticket}", follow_redirects=False)
        assert r1.status_code == 302
        assert r1.headers["location"] == "/admin"
        assert "gw_admin=" in r1.headers.get("set-cookie", "")
        assert not t_path.exists()

        # Replay of the exact same ticket is rejected (burned on 1st read)
        r2 = client.get(f"/__zy/admin/ssh-sso?t={ticket}", follow_redirects=False)
        assert r2.status_code == 302
        assert r2.headers["location"] == "/login"




def test_device_metadata_masks_addresses_and_never_echoes_user_agents():
    from gateway.zy._db.admin_settings import mask_client_ip, summarize_user_agent

    examples = {
        "": "", "<svg onload=alert(1)>": "",
        "Windows NT 10.0 Chrome/120 Safari/537 Edg/120": "Windows PC · Edge",
        "iPad CPU OS 16 like Mac OS X Safari/605": "iPad · Safari",
        "iPhone like Mac OS X CriOS/129 Mobile Safari/604": "iPhone · Chrome",
        "Macintosh Intel Mac OS X Firefox/133": "Mac · Firefox",
        "X11 Linux Chrome/120 Safari/537": "Linux · Chrome",
        "Linux Android 14 Chrome/120 EdgA/119": "Android · Edge",
    }
    for ua, expected in examples.items():
        assert summarize_user_agent(ua) == expected
        assert len(summarize_user_agent(ua * 100)) <= 64
    assert mask_client_ip("203.0.113.55") == "203.0.113.*"
    assert mask_client_ip("2001:0db8:abcd:fe::4567") == "2001:db8:abcd::*"
    assert mask_client_ip("fe80::1%eth0") == "fe80:0:0::*"
    for value in ("", "unknown", "203.0.113.258", "invalid://203.0.113.4"):
        assert mask_client_ip(value) == ""


def test_admin_unlock_lease_schema_upgrade_preserves_existing_lease(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    path = tmp_path / "gateway" / "egg_relay.db"
    store = zy_db.ZyStore(path)
    old = store.create_admin_unlock_lease(1, browser_bind_hash="old", source="password")
    with closing(store._connect()) as conn, conn:
        for column in ("trusted", "device_label", "ip_masked"):
            conn.execute(f"ALTER TABLE admin_unlock_leases DROP COLUMN {column}")
    upgraded = zy_db.ZyStore(path)
    assert upgraded.get_admin_unlock_lease(old["lease_id"]) == old
    item, = upgraded.list_active_admin_devices("old")
    assert item["is_current"] and not item["trusted"]
    assert item["device_label"] == "已授权设备" and item["ip_masked"] == "--"


class TestDeletedKeysFiltered(unittest.TestCase):
    """已被删除（软删除或硬删除）的密钥不应出现在 /__gateway/quota/keys。"""

    def test_filters_soft_and_hard_deleted_keys_when_db_present(self):
        import sqlite3

        db_path = _tmp_path(f"_gwtmp_{uuid.uuid4().hex[:8]}_oneapi.db")
        orig_db = os.environ.get("GATEWAY_NEWAPI_DB")
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "create table tokens (id integer primary key, name text, key text, deleted_at text)"
            )
            conn.execute(
                "insert into tokens (name, key, deleted_at) values (?, ?, null)",
                ("alive-key", "alive123456"),
            )
            conn.execute(
                "insert into tokens (name, key, deleted_at) values (?, ?, ?)",
                ("soft-deleted", "softdead999", "2026-12-12 10:00:00"),
            )
            conn.commit()
            conn.close()

            gw.quota_store.consume("sk-alive123456", "gemini-4-argon")
            gw.quota_store.consume("sk-softdead999", "gemini-4-argon")
            gw.quota_store.consume("sk-harddead000", "gemini-4-argon")

            os.environ["GATEWAY_NEWAPI_DB"] = str(db_path)
            client = TestClient(gw.app, base_url=ADMIN_HOST)
            _lease_login(client)

            r = client.get("/__gateway/quota/keys")
            self.assertEqual(r.status_code, 200)
            names = [item["name"] for item in r.json()["keys"]]
            self.assertEqual(names, ["alive-key"])
        finally:
            if orig_db is None:
                os.environ.pop("GATEWAY_NEWAPI_DB", None)
            else:
                os.environ["GATEWAY_NEWAPI_DB"] = orig_db
            if db_path.exists():
                db_path.unlink()

    def test_localhost_is_admin_only_when_not_public(self):
        client = TestClient(gw.app)
        self.assertEqual(
            client.get("/login", headers={"host": "127.0.0.1:3001"}).status_code,
            200,
        )
        self.assertEqual(
            client.get(
                "/login",
                headers={"host": "127.0.0.1:3001", "cf-connecting-ip": "1.2.3.4"},
            ).status_code,
            404,
        )

    def test_ensure_admin_unlimited_quota_tops_up_only_admins(self):
        import sqlite3

        db_path = _tmp_path(f"_gwtmp_{uuid.uuid4().hex[:8]}_users.db")
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "create table users (id integer primary key, username text, role integer, quota integer)"
            )
            conn.execute("insert into users values (1, 'root', 100, 1000)")
            conn.execute("insert into users values (2, 'normal', 1, 1000)")
            conn.commit()
            conn.close()

            changed = gw._ensure_admin_unlimited_quota(str(db_path))
            self.assertEqual(changed, 1)

            conn = sqlite3.connect(str(db_path))
            rows = dict(conn.execute("select username, quota from users").fetchall())
            conn.close()
            self.assertEqual(rows["root"], gw._ADMIN_QUOTA_TARGET)
            self.assertEqual(rows["normal"], 1000)
        finally:
            if db_path.exists():
                db_path.unlink()

    def test_signed_cookie_survives_store_reopen_and_parses_uid(self):
        db = gw.zy_db
        self.addCleanup(setattr, db, "_GLOBAL_STORE", db._GLOBAL_STORE)
        path = _tmp_path(f"{uuid.uuid4().hex}.db")
        db.reset_store_for_test(path)
        client = TestClient(gw.app, base_url=ADMIN_HOST)
        _lease_login(client, uid=7)
        db.reset_store_for_test(path)
        headers = client.build_request("GET", "/admin").headers.raw
        request = Request({"type": "http", "headers": [(k.lower(), v) for k, v in headers]})
        auth = gw.admin_auth
        request.state.browser_bind_hash = auth.token_hash(request.cookies["zy_browser_id"])
        claims = auth.read_token(gw._admin_secret(), request.cookies["gw_admin"], "session")
        self.assertEqual(gw._parse_admin_cookie(request), (False, None))
        asyncio.run(auth.check_session(request, claims))
        self.assertEqual(gw._parse_admin_cookie(request), (True, 7))

    def test_cache_list_single_char_name_and_delete_by_key_id(self):
        import sqlite3

        db_path = _tmp_path(f"_gwtmp_{uuid.uuid4().hex[:8]}_cache.db")
        orig_db = os.environ.get("GATEWAY_NEWAPI_DB")
        gw.cache_store.clear()
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "create table tokens (id integer primary key, name text, key text, deleted_at text)"
            )
            conn.execute(
                "insert into tokens (name, key, deleted_at) values (?, ?, null)",
                ("A", "singlechar123"),
            )
            conn.commit()
            conn.close()

            os.environ["GATEWAY_NEWAPI_DB"] = str(db_path)
            gw.cache_store.save("sk-singlechar123", "gemini-3.8-flash", "cached-body")

            client = TestClient(gw.app, base_url=ADMIN_HOST)
            _lease_login(client)

            r_list = client.get("/__gateway/cache")
            self.assertEqual(r_list.status_code, 200)
            items = r_list.json()["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["key_name"], "A")
            self.assertFalse(items[0]["key_deleted"])

            kid = items[0]["key_id"]
            r_del = client.delete(f"/__gateway/cache?key_id={kid}&model=gemini-3.8-flash")
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["removed"], 1)
            self.assertEqual(gw.cache_store.stats()["entries"], 0)
        finally:
            gw.cache_store.clear()
            if orig_db is None:
                os.environ.pop("GATEWAY_NEWAPI_DB", None)
            else:
                os.environ["GATEWAY_NEWAPI_DB"] = orig_db
            if db_path.exists():
                db_path.unlink()

    def test_admin_api_contracts_match_ui(self):
        client = TestClient(gw.app, base_url=ADMIN_HOST)
        _lease_login(client)
        h = client.get("/__gateway/health").json()
        self.assertIn("requests", h["stats"])
        l = client.get("/__gateway/logs?limit=5").json()
        self.assertIn("keys", l)
        self.assertIn("error", l["stats"])

    def test_standalone_token_crud_and_login(self):
        gw.token_store.clear()
        client = TestClient(gw.app, base_url=ADMIN_HOST)
        # 错误密码 401
        bad = client.post(
            "/__gateway/login",
            json={"password": "wrong-password"},
        )
        self.assertEqual(bad.status_code, 401)
        # 正确密码 200 并写 cookie
        ok = client.post(
            "/__gateway/login",
            json={"password": gw._admin_password()},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["success"])
        csrf_hdr = {"X-CSRF-Token": ok.cookies.get("gw_csrf") or ""}

        # 新建/列出/禁用/启用/删除密钥
        c_resp = client.post(
            "/api/token/",
            headers=csrf_hdr,
            json={"name": "朋友甲"},
        )
        self.assertEqual(c_resp.status_code, 200)
        tok = c_resp.json()["data"]
        full_key = "sk-" + tok["key"]
        self.assertIsNotNone(gw.token_store.verify(full_key))

        # 禁用后校验失败
        t_resp = client.post(
            f"/api/token/{tok['id']}/toggle",
            headers=csrf_hdr,
        )
        self.assertEqual(t_resp.status_code, 200)
        self.assertEqual(t_resp.json()["data"]["status"], 2)
        self.assertIsNone(gw.token_store.verify(full_key))

        # 删除
        d_resp = client.delete(
            f"/api/token/{tok['id']}",
            headers=csrf_hdr,
        )
        self.assertEqual(d_resp.status_code, 200)
        self.assertEqual(len(gw.token_store.list_all()), 0)

    def test_my_quota_public_route_and_legacy_host_boundary(self):
        from unittest import mock

        legacy = gw.token_store.create("quota-friend")
        self.addCleanup(gw.token_store.delete, legacy["id"])
        body = {"key": "sk-" + legacy["key"]}
        public = "https://yunmaomao.org"
        with (mock.patch.object(gw, "GATEWAY_ADMIN_HOST", "console.yunmaomao.org"),
              mock.patch.object(gw, "_fetch_known_models", return_value=[MODEL])):
            for origin in (public, "https://" + gw.GATEWAY_ADMIN_HOST, ADMIN_HOST):
                client = TestClient(gw.app, base_url=origin, follow_redirects=False)
                for path in ("/v1/my-quota", "/__gateway/my-quota"):
                    with self.subTest(origin=origin, path=path):
                        bad = client.post(path, json={"key": "sk-invalid"})
                        good = client.post(path, json=body)
                        if origin == public and path == "/__gateway/my-quota":
                            for response in (bad, good):
                                self.assertEqual(response.status_code, 404)
                                self.assertEqual(response.json(), {"error": "not found"})
                                self.assertNotIn("set-cookie", response.headers)
                        else:
                            self.assertEqual(bad.status_code, 401)
                            self.assertEqual(good.status_code, 200)
                            self.assertTrue(good.json()["success"])
                            self.assertEqual(good.json()["name"], "quota-friend")
