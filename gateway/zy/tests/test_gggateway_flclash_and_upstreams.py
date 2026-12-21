"""Unit & integration tests for:
1. GGGateway standardized `pg-*` 1:1 catalog, `-minimal/-low/-medium/-high/-xhigh` thinking expansion,
   JSPB `XHIGH=6` wire encoding, and seamless SQLite migration from legacy 7-series buckets.
2. Genuine Built-in FlClash multi-profile repository, 100% original `proxy-groups` & `rules` preservation,
   per-profile `selected_map` replay, outbound mode switch, active connections chain, and log buffer.
3. Independent Upstream Claude Code OAuth anti-ban locks (`access_scope`, `min_interval_sec`, FlClash host pin).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import httpx

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AISTUDIO_SRC = _REPO_ROOT / "aistudio-api" / "src"
for p in (str(_REPO_ROOT), str(_AISTUDIO_SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

from aistudio_api.api.schemas import GeminiGenerateContentRequest  # noqa: E402
from aistudio_api.application import gggateway_catalog, moon_upstream  # noqa: E402
from aistudio_api.application.chat_service import normalize_gemini_request  # noqa: E402
from aistudio_api.infrastructure.gateway.wire_types import ThinkingLevel  # noqa: E402
from gateway.zy import db as zy_db, mihomo_mgr  # noqa: E402


def test_gggateway_catalog_thinking_levels_xhigh_wire_and_1to1_quotas() -> None:
    # 1. Exact GGGateway 10 base models & thinking level matrices
    assert [s.pg_id for s in gggateway_catalog.GGGATEWAY_BASE_MODELS] == [
        "pg-gemini-4-carbon",
        "pg-gemini-4-neon",
        "pg-gemini-3.1-pro-preview",
        "pg-gemini-4-hydrogen",
        "pg-gemini-helium",
        "pg-gemini-3.8-flash",
        "pg-gemini-3.6-flash",
        "pg-gemini-3-flash-preview",
        "pg-gemini-3.5-flash-lite",
        "pg-gemini-3.1-flash-lite",
    ]
    assert gggateway_catalog.fallback_thinking_levels("gemini-helium") == [
        "MINIMAL",
        "LOW",
        "MEDIUM",
        "HIGH",
        "XHIGH",
    ]
    assert gggateway_catalog.fallback_thinking_levels("gemini-4-neon") == [
        "LOW",
        "MEDIUM",
        "HIGH",
        "XHIGH",
    ]
    # Clamping unsupported MINIMAL on gemini-4-neon -> LOW, XHIGH on gemini-4-carbon -> HIGH
    assert gggateway_catalog.clamp_thinking_level("MINIMAL", "gemini-4-neon") == "LOW"
    assert gggateway_catalog.clamp_thinking_level("XHIGH", "gemini-4-carbon") == "HIGH"
    assert gggateway_catalog.clamp_thinking_level("XHIGH", "gemini-helium") == "XHIGH"

    # 2. Wire encoding: XHIGH must encode to JSPB enum code 6 ([1, None, None, 6])
    assert int(ThinkingLevel.XHIGH) == 6
    req = GeminiGenerateContentRequest.model_validate(
        {"contents": [{"role": "user", "parts": [{"text": "hello helium"}]}]}
    )
    norm_req = normalize_gemini_request(req, "pg-gemini-helium-xhigh")
    assert norm_req.model == "models/gemini-helium"
    assert norm_req.generation_config_overrides is not None
    assert norm_req.generation_config_overrides["thinking_config"] == [1, None, None, 6]

    # 3. 1:1 distinct AI Studio Playground quota caps (3.5-flash-lite != 3.1-flash-lite; 3.6-flash != 3-flash-preview)
    assert gggateway_catalog.built_in_quota_cap("gemini-3.5-flash-lite", "Free") == (100, 11_000_000)
    assert gggateway_catalog.built_in_quota_cap("gemini-3.1-flash-lite", "Free") == (100, 5_000_000)
    assert gggateway_catalog.built_in_quota_cap("gemini-3.6-flash", "Pro") == (100, 25_000_000)
    assert gggateway_catalog.built_in_quota_cap("gemini-3-flash-preview", "Pro") == (100, 11_000_000)
    assert gggateway_catalog.built_in_quota_cap("gemini-4-neon", "Ultra") == (100, 15_000_000)
    assert gggateway_catalog.built_in_quota_cap("gemini-helium", "Ultra") == (150, 35_000_000)


def test_legacy_7_series_sqlite_seamless_migration_to_1to1_pg_entries(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_vps.db"
    # Bootstrap DB then inject legacy 4C / 4He rows & active user grant to simulate live VPS upgrade
    store_init = zy_db.ZyStore(db_file)
    _, key_u = store_init.issue_or_get_discord_key(discord_id="u_mig", username="migrator")
    conn = sqlite3.connect(str(db_file))
    conn.execute("DELETE FROM model_buckets")
    conn.execute(
        "INSERT INTO model_buckets (id, display_name, match_patterns_json, default_daily_limit, min_claim, max_claim, daily_pool_override, enabled, sort_order, updated_at) VALUES ('4He', '4He · Helium', '[\"helium\"]', 40, 30, 50, 180, 1, 25, 1)"
    )
    conn.execute(
        "INSERT INTO quota_grants (pt_date, window_idx, discord_id, bucket_id, granted_quota, used_valid, status, audit_status, created_at, updated_at) VALUES (?, 1, 'u_mig', '4He', 35, 3, 'active', 'pending', 1, 1)",
        (zy_db.pt_date_key(),),
    )
    conn.commit()
    conn.close()

    # Re-open ZyStore -> triggers automatic migration!
    migrated = zy_db.ZyStore(db_file)
    b_ids = [b["id"] for b in migrated.list_buckets()]
    assert "4He" not in b_ids
    assert "pg-gemini-helium" in b_ids
    he_bucket = next(b for b in migrated.list_buckets() if b["id"] == "pg-gemini-helium")
    assert he_bucket["daily_pool_override"] == 180

    # User's active 4He grant was migrated to `pg-gemini-helium` and accepts `pg-gemini-helium-xhigh`!
    dec = migrated.acquire_quota_slot(key_u["key_value"], "抗截断-pg-gemini-helium-xhigh")
    assert dec.allowed is True
    assert dec.bucket_id == "pg-gemini-helium"
    migrated.commit_quota_slot(dec.reservation)


class _FakeFlClashController:
    def __init__(self) -> None:
        self.mode = "rule"
        self.selected: dict[str, str] = {
            "AI 策略总组": "狮城自动组",
            "Claude 静态家宽": "US-Static-Residential-01",
        }
        self.closed_ids: list[str] = []
        self.reloaded_paths: list[str] = []

    async def get(self, url: str, **kwargs) -> httpx.Response:
        if url.startswith("https://sub1.example.com"):
            import base64

            b64_title = "base64:" + base64.b64encode("主力精品专线".encode("utf-8")).decode("ascii")
            yaml_body = """
mixed-port: 7890
allow-lan: true
tun:
  enable: true
proxies:
  - { name: "SG-Node-01", type: vless, server: sg1.example.com, port: 443, uuid: "111" }
  - { name: "SG-Node-02", type: hysteria2, server: sg2.example.com, port: 443, password: "222" }
  - { name: "US-Static-Residential-01", type: trojan, server: us1.example.com, port: 443, password: "333" }
proxy-groups:
  - name: "AI 策略总组"
    type: select
    proxies: ["狮城自动组", "故障转移组", "SG-Node-01", "SG-Node-02"]
  - name: "狮城自动组"
    type: url-test
    url: "https://aistudio.google.com/generate_204"
    interval: 300
    proxies: ["SG-Node-01", "SG-Node-02"]
  - name: "故障转移组"
    type: fallback
    proxies: ["SG-Node-01", "SG-Node-02"]
  - name: "Claude 静态家宽"
    type: select
    proxies: ["US-Static-Residential-01"]
rules:
  - DOMAIN-SUFFIX,googleapis.com,AI 策略总组
  - DOMAIN-SUFFIX,google.com,AI 策略总组
  - MATCH,AI 策略总组
"""
            return httpx.Response(
                200,
                text=yaml_body,
                headers={
                    "Subscription-Userinfo": "upload=1073741824; download=9663676416; total=536870912000; expire=1893456000",
                    "Profile-Title": b64_title,
                },
                request=httpx.Request("GET", url),
            )
        if url.endswith("/version"):
            return httpx.Response(200, json={"version": "Mihomo Meta v1.19.35"}, request=httpx.Request("GET", url))
        if url.endswith("/configs"):
            return httpx.Response(
                200,
                json={"mode": self.mode, "log-level": "info"},
                request=httpx.Request("GET", url),
            )
        if url.endswith("/connections"):
            return httpx.Response(
                200,
                json={
                    "uploadTotal": 204800,
                    "downloadTotal": 1048576,
                    "memory": 38797312,
                    "connections": [
                        {
                            "id": "conn-1",
                            "metadata": {
                                "network": "tcp",
                                "type": "HTTP",
                                "host": "alkalimakersuite-pa.clients6.google.com",
                                "destinationIP": "142.250.1.95",
                                "destinationPort": "443",
                            },
                            "upload": 12000,
                            "download": 84000,
                            "start": "2026-12-20T03:20:00Z",
                            "chains": ["SG-Node-01", "狮城自动组", "AI 策略总组"],
                            "rule": "DOMAIN-SUFFIX",
                            "rulePayload": "google.com",
                        }
                    ],
                },
                request=httpx.Request("GET", url),
            )
        if url.endswith("/proxies"):
            return httpx.Response(
                200,
                json={
                    "proxies": {
                        "AI 策略总组": {
                            "type": "Selector",
                            "now": self.selected.get("AI 策略总组", "狮城自动组"),
                            "all": ["狮城自动组", "故障转移组", "SG-Node-01", "SG-Node-02"],
                        },
                        "狮城自动组": {
                            "type": "URLTest",
                            "now": "SG-Node-01",
                            "all": ["SG-Node-01", "SG-Node-02"],
                        },
                        "故障转移组": {
                            "type": "Fallback",
                            "now": "SG-Node-01",
                            "all": ["SG-Node-01", "SG-Node-02"],
                        },
                        "Claude 静态家宽": {
                            "type": "Selector",
                            "now": self.selected.get("Claude 静态家宽", "US-Static-Residential-01"),
                            "all": ["US-Static-Residential-01"],
                        },
                        "SG-Node-01": {"type": "Vless", "udp": True, "history": [{"delay": 68}]},
                        "SG-Node-02": {"type": "Hysteria2", "udp": True, "history": [{"delay": 92}]},
                        "US-Static-Residential-01": {"type": "Trojan", "udp": True, "history": [{"delay": 155}]},
                    }
                },
                request=httpx.Request("GET", url),
            )
        return httpx.Response(404, request=httpx.Request("GET", url))

    async def put(self, url: str, **kwargs) -> httpx.Response:
        body = kwargs.get("json") or {}
        if "/configs" in url:
            self.reloaded_paths.append(str(body.get("path") or ""))
            return httpx.Response(204, request=httpx.Request("PUT", url))
        if "/proxies/" in url:
            from urllib.parse import unquote

            grp = unquote(url.split("/proxies/", 1)[1])
            self.selected[grp] = str(body.get("name") or "")
            return httpx.Response(204, request=httpx.Request("PUT", url))
        return httpx.Response(200, request=httpx.Request("PUT", url))

    async def patch(self, url: str, **kwargs) -> httpx.Response:
        body = kwargs.get("json") or {}
        if "mode" in body:
            self.mode = str(body["mode"])
        return httpx.Response(204, request=httpx.Request("PATCH", url))

    async def delete(self, url: str, **kwargs) -> httpx.Response:
        if "/connections/" in url:
            self.closed_ids.append(url.rsplit("/", 1)[1])
        return httpx.Response(204, request=httpx.Request("DELETE", url))


def test_flclash_multi_profiles_native_proxy_groups_mode_connections_and_logs(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    mihomo_mgr._SPEED_HISTORY.clear()
    mihomo_mgr.clear_mihomo_logs()
    fake = _FakeFlClashController()
    monkeypatch.setattr(mihomo_mgr, "_fetch_subscription", fake.get)

    async def _scenario() -> None:
        # 1. Import remote subscription Profile #1 -> preserves ALL 4 original proxy-groups & rules, strips tun!
        res1 = await mihomo_mgr.save_url_profile(
            fake,  # type: ignore[arg-type]
            "https://sub1.example.com/clash.yaml",
            auto_update_minutes=360,
            activate=True,
        )
        assert res1["ok"] is True
        assert res1["profile"]["name"] == "主力精品专线"
        assert res1["group_count"] == 4

        active_yaml = mihomo_mgr.mihomo_config_path().read_text(encoding="utf-8")
        assert "tun:" not in active_yaml
        assert "allow-lan: false" in active_yaml
        assert "AI 策略总组" in active_yaml and "Claude 静态家宽" in active_yaml
        assert "DOMAIN-SUFFIX,googleapis.com,AI 策略总组" in active_yaml

        # 2. Save Profile #2 (local backup YAML) without activating, then switch between profiles!
        backup_yaml = """
proxies:
  - { name: "JP-Backup-01", type: ss, server: jp.example.com, port: 443, cipher: aes-128-gcm, password: "pw" }
proxy-groups:
  - { name: "备用总组", type: select, proxies: ["JP-Backup-01", "DIRECT"] }
rules:
  - MATCH,备用总组
"""
        res2 = await mihomo_mgr.save_yaml_profile(
            fake,  # type: ignore[arg-type]
            backup_yaml,
            name="日本备用机场",
            activate=False,
        )
        assert res2["profiles"]["count"] == 2

        # Select node inside specific group on Profile #1 -> saved in Profile #1 selected_map
        ok_sel, _ = await mihomo_mgr.select_mihomo_node(
            fake,  # type: ignore[arg-type]
            "SG-Node-02",
            group_name="AI 策略总组",
        )
        assert ok_sel is True

        # Switch to Profile #2 and back to Profile #1 -> replays selected_map (`SG-Node-02`)!
        p1_id = res1["profile"]["id"]
        p2_id = res2["profile"]["id"]
        await mihomo_mgr.activate_profile(fake, p2_id)  # type: ignore[arg-type]
        fake.selected["AI 策略总组"] = "狮城自动组"
        await mihomo_mgr.activate_profile(fake, p1_id)  # type: ignore[arg-type]
        assert fake.selected["AI 策略总组"] == "SG-Node-02"

        # 3. Override rules (e.g. pinning Claude OAuth upstream domain)
        ov_res = await mihomo_mgr.update_override_rules_and_reload(
            fake,  # type: ignore[arg-type]
            ["DOMAIN-SUFFIX,anthropic.com,Claude 静态家宽"],
        )
        assert "DOMAIN-SUFFIX,anthropic.com,Claude 静态家宽" in ov_res["override_rules"]
        reloaded_text = mihomo_mgr.mihomo_config_path().read_text(encoding="utf-8")
        assert "DOMAIN-SUFFIX,anthropic.com,Claude 静态家宽" in reloaded_text

        # 4. Live status returns all 4 groups, speed_history, and mode switch works
        st = await mihomo_mgr.get_mihomo_status(fake)  # type: ignore[arg-type]
        assert st["reachable"] is True
        assert [g["name"] for g in st["groups"]] == [
            "AI 策略总组",
            "狮城自动组",
            "故障转移组",
            "Claude 静态家宽",
        ]
        assert len(st["speed_history"]) >= 1

        ok_m, _ = await mihomo_mgr.set_outbound_mode(fake, "global")  # type: ignore[arg-type]
        assert ok_m is True and fake.mode == "global"

        # 5. Active connections chain (`AI 策略总组 -> 狮城自动组 -> SG-Node-01`) & single close
        conns = await mihomo_mgr.get_active_connections(fake, search="google")  # type: ignore[arg-type]
        assert conns["count"] == 1
        assert conns["connections"][0]["chains"] == ["AI 策略总组", "狮城自动组", "SG-Node-01"]
        assert conns["connections"][0]["landing_node"] == "SG-Node-01"
        ok_c, _ = await mihomo_mgr.close_single_connection(fake, "conn-1")  # type: ignore[arg-type]
        assert ok_c is True and fake.closed_ids == ["conn-1"]

        # 6. Logs ring buffer filtering
        mihomo_mgr._append_log_entry("info", "[TCP] alkalimakersuite-pa.clients6.google.com match DOMAIN-SUFFIX using AI 策略总组[SG-Node-01]")
        mihomo_mgr._append_log_entry("warning", "[DNS] fallback query timeout")
        logs_warn = mihomo_mgr.get_mihomo_logs(level="warning")
        assert logs_warn["count"] == 1
        assert "DNS" in logs_warn["logs"][0]["payload"]

    asyncio.run(_scenario())


def test_independent_upstream_claude_oauth_protection_locks(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AISTUDIO_UPSTREAM_ALLOW_PRIVATE", "1")
    monkeypatch.setattr(moon_upstream, "_storage_path", lambda: tmp_path / "independent_upstreams.json")
    monkeypatch.setattr(moon_upstream, "_upstreams_cache", None)
    monkeypatch.setattr(moon_upstream, "_last_dispatch_ts", {})

    created = moon_upstream.create_upstream(
        {
            "name": "Claude Code OAuth",
            "base_url": "https://claude-oauth.example.invalid",
            "api_key": "sk-claude-secret-key",
            "prefix": "claude-",
            "max_concurrency": 1,
            "min_interval_sec": 30.0,
            "access_scope": "whitelist",
            "whitelist_discord_ids": "10001, 10002",
            "outbound_mode": "flclash",
            "flclash_group": "Claude 静态家宽",
        }
    )
    assert created["access_scope"] == "whitelist"
    assert created["whitelist_discord_ids"] == ["10001", "10002"]
    assert created["outbound_mode"] == "flclash"
    assert created["min_interval_sec"] == 30.0

    raw_u = moon_upstream.load_upstreams()[0]
    assert moon_upstream.resolve_effective_proxy_url(raw_u) == "http://127.0.0.1:7890"
    assert moon_upstream.is_caller_allowed(raw_u, caller_discord_id="99999", caller_is_admin=False) is False
    assert moon_upstream.is_caller_allowed(raw_u, caller_discord_id="10002", caller_is_admin=False) is True
    assert moon_upstream.is_caller_allowed(raw_u, caller_discord_id="", caller_is_admin=True) is True

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            self.proxy = kwargs.get("proxy")

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            return httpx.Response(
                200,
                json={"id": "msg_1", "choices": [{"message": {"content": "claude ok"}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(moon_upstream.httpx, "AsyncClient", _FakeAsyncClient)

    async def _run_calls() -> None:
        body = {"model": "claude-sonnet-4-5", "messages": [{"role": "user", "content": "hi"}]}
        # 1. Unauthorized public user -> 403 permission_error
        r_deny = await moon_upstream.forward_openai_chat(
            body, "claude-sonnet-4-5", caller_discord_id="stranger", caller_is_admin=False
        )
        assert r_deny.status_code == 403

        # 2. Whitelisted user first call -> 200 OK
        r_ok = await moon_upstream.forward_openai_chat(
            body, "claude-sonnet-4-5", caller_discord_id="10001", caller_is_admin=False
        )
        assert r_ok.status_code == 200

        # 3. Immediate second call within 30s cooldown (>20s max_wait_sec) -> 429 anti-ban cooldown lock!
        r_cool = await moon_upstream.forward_openai_chat(
            body, "claude-sonnet-4-5", caller_discord_id="10001", caller_is_admin=False
        )
        assert r_cool.status_code == 429
        assert "Retry-After" in r_cool.headers

    asyncio.run(_run_calls())


def test_flclash_5_module_workbench_and_gggateway_ui_contracts() -> None:
    from gateway.zy.admin_zy_ui import ADMIN_ZY_HTML
    from gateway.zy.portal_ui import PORTAL_HTML

    assert "FLClash" in ADMIN_ZY_HTML
    for endpoint in (
        "/__zy/admin/mihomo/test-delay",
        "/__zy/admin/mihomo/profiles",
        "/__zy/admin/mihomo/connections",
        "/__zy/admin/mihomo/logs",
        "/__zy/admin/mihomo/services/probe",
        "/__zy/admin/mihomo/override-rules",
    ):
        assert endpoint in ADMIN_ZY_HTML, f"Missing FlClash endpoint {endpoint} in ADMIN_ZY_HTML"
    assert "zy_fc_accent" in ADMIN_ZY_HTML and "zy_fc_accent" in PORTAL_HTML
    assert "Claude Code OAuth" in ADMIN_ZY_HTML
    assert "min_interval_sec" in ADMIN_ZY_HTML
    assert "thinking_levels" in ADMIN_ZY_HTML
    assert "-xhigh" in PORTAL_HTML
    # Verify FlClash 2-column independent accordion & 4-page multi-level portal navigation
    assert "fc-group-cols" in ADMIN_ZY_HTML and "expandedGroups" in ADMIN_ZY_HTML
    for nav_label in ("开锅摇号", "我的饭票", "酒馆接入", "信誉与申诉"):
        assert nav_label in PORTAL_HTML, f"Missing 4-page portal nav {nav_label}"
    assert "本锅暂无可申配额" in PORTAL_HTML and "lotApplyModal" in PORTAL_HTML


def test_small_pool_smart_window_floor_and_stale_legacy_caps_migration(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from gateway.zy import lottery_engine

    # 1. Pure algorithm test:
    # Single Pro account on pg-gemini-4-neon (50 * 0.85 = 42 daily pool, max_claim = 30)
    # Without floor, 42 / 4 = [10, 10, 11, 11] (collapsing Window 1 into 10~10!).
    # With smart floor=30, Window 1 unlocks full 30 so users can pull the 10~30 slider freely!
    assert lottery_engine.split_daily_pool(42, 4, min_window_floor=30) == [30, 12, 0, 0]
    assert lottery_engine.cumulative_unlocked_pool(42, 1, 4, min_window_floor=30) == 30
    assert lottery_engine.cumulative_unlocked_pool(42, 2, 4, min_window_floor=30) == 42
    # Large pool (240 >= 30*4) still splits evenly [60, 60, 60, 60]
    assert lottery_engine.split_daily_pool(240, 4, min_window_floor=30) == [60, 60, 60, 60]

    # 2. End-to-end ZyStore test with stale pre-migration `upstream_bucket_caps_json` keys ("4N": 50, "4C": 0)
    store = zy_db.ZyStore(tmp_path / "smart_floor.db")
    store.set_settings({"upstream_bucket_caps_json": json.dumps({"4N": 50, "4C": 0, "4He": 100})})
    assert store.has_complete_upstream_caps() is False  # triggers auto-refresh in routes because 3.6-flash etc. missing

    w1_ts = datetime(2026, 12, 19, 8, 5, 0, tzinfo=timezone.utc).timestamp()
    st = store.get_portal_lottery_state(now=w1_ts)
    pools_by_id = {p["id"]: p for p in st["pools"]}

    # Stale "4N": 50 was seamlessly canonicalized to "pg-gemini-4-neon" -> 42 daily -> Window 1 gets full 30 (effective_max_claim=30, NOT 10!)
    neon = pools_by_id["pg-gemini-4-neon"]
    assert neon["daily_pool_total"] == 42
    assert neon["window_pool_available"] == 30
    assert neon["min_claim"] == 10 and neon["effective_max_claim"] == 30 and neon["can_apply"] is True

    # Zero-account "4C": 0 -> effective_max_claim=0, can_apply=False
    carbon = pools_by_id["pg-gemini-4-carbon"]
    assert carbon["window_pool_available"] == 0
    assert carbon["effective_max_claim"] == 0 and carbon["can_apply"] is False


