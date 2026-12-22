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
    # Approved catalog and thinking levels.
    assert [s.pg_id for s in gggateway_catalog.GGGATEWAY_BASE_MODELS] == [
        "pg-gemini-4-carbon",
        "pg-gemini-4-neon",
        "pg-gemini-3.1-pro-preview",
        "pg-gemini-4-hydrogen",
        "pg-gemini-helium",
        "pg-gemini-3.8-flash",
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
    norm_req = normalize_gemini_request(req, " pg-gemini-helium-xhigh  ")
    assert norm_req.model == "models/gemini-helium"
    assert norm_req.generation_config_overrides is not None
    assert norm_req.generation_config_overrides["thinking_config"] == [1, None, None, 6]

    assert gggateway_catalog.built_in_quota_cap("gemini-3.8-flash", "Pro") == (100, 25_000_000)
    for base in ("gemini-3.6-flash", "gemini-3.1-flash-lite", "gemini-robotics-er-2-preview", "gemini-2.5-pro"):
        assert not gggateway_catalog.is_chat_catalog_entry({"id": base, "capabilityCodes": [1]})
        assert gggateway_catalog.built_in_quota_cap(base, "Pro") == (0, 0)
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
    assert store.has_complete_upstream_caps() is False

    w1_ts = datetime(2026, 12, 19, 8, 5, 0, tzinfo=timezone.utc).timestamp()
    st = store.get_portal_lottery_state(now=w1_ts)
    pools_by_id = {p["id"]: p for p in st["pools"]}

    # Stale "4N": 50 was seamlessly canonicalized to "pg-gemini-4-neon" -> 50 daily (100% pool ratio) -> Window 1 gets full 30 (effective_max_claim=30, NOT 12!)
    neon = pools_by_id["pg-gemini-4-neon"]
    assert neon["daily_pool_total"] == 50
    assert neon["window_pool_available"] == 30
    assert neon["min_claim"] == 10 and neon["effective_max_claim"] == 30 and neon["can_apply"] is True

    # Zero-account "4C": 0 -> effective_max_claim=0, can_apply=False
    carbon = pools_by_id["pg-gemini-4-carbon"]
    assert carbon["window_pool_available"] == 0
    assert carbon["effective_max_claim"] == 0 and carbon["can_apply"] is False


def test_round5_manual_key_deduction_rollover_bonus_pot_and_easter_egg(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    # 1. Legacy 0.85 setting auto-migrates once to 1.0 on existing DBs
    db_file = tmp_path / "round5.db"
    store = zy_db.ZyStore(db_file)
    assert store.get_lottery_config()["pool_safety_ratio"] == 1.0

    # Configure 8-account-like caps: 4-carbon=150, 4-neon=450, 3.1-pro=450
    store.set_settings(
        {
            "upstream_bucket_caps_json": json.dumps(
                {
                    "pg-gemini-4-carbon": 150,
                    "pg-gemini-4-neon": 450,
                    "pg-gemini-3.1-pro-preview": 450,
                    "pg-gemini-3.8-flash": 100,
                }
            )
        }
    )
    store.upsert_bucket("pg-gemini-3.8-flash", min_claim=10, max_claim=30, daily_pool_override=100)

    # 2. Permanent manual key deducts ONLY configured buckets (4-carbon: 25, 4-neon: 25), leaving 3.1-pro untouched at 450
    mkey = store.create_manual_key(
        name="owner-perm",
        bucket_limits_override={"pg-gemini-4-carbon": 25, "pg-gemini-4-neon": 25, "pg-gemini-3.1-pro-preview": 0},
    )
    # BJT 2026-12-19 16:05 (UTC 08:05) -> Window 1 open
    w1_open = datetime(2026, 12, 19, 8, 5, 0, tzinfo=timezone.utc).timestamp()
    st1 = store.get_portal_lottery_state(now=w1_open)
    pmap1 = {p["id"]: p for p in st1["pools"]}
    assert pmap1["pg-gemini-4-carbon"]["raw_upstream_cap"] == 150
    assert pmap1["pg-gemini-4-carbon"]["manual_reserved_quota"] == 25
    assert pmap1["pg-gemini-4-carbon"]["daily_pool_total"] == 125
    # floor(125 * 0.25) = 31 for Pot 1!
    assert pmap1["pg-gemini-4-carbon"]["window_pool_available"] == 31
    assert pmap1["pg-gemini-4-neon"]["daily_pool_total"] == 425
    assert pmap1["pg-gemini-3.1-pro-preview"]["daily_pool_total"] == 450

    # Disabling manual key restores full 150 ceiling immediately; re-enabling deducts 25 again
    store.update_key(mkey["id"], {"enabled": False})
    assert {p["id"]: p for p in store.get_portal_lottery_state(now=w1_open)["pools"]}["pg-gemini-4-carbon"]["daily_pool_total"] == 150
    store.update_key(mkey["id"], {"enabled": True})
    assert {p["id"]: p for p in store.get_portal_lottery_state(now=w1_open)["pools"]}["pg-gemini-4-carbon"]["daily_pool_total"] == 125

    # 3. Progressive rollover + early return + Temporary Bonus Pot R between Pot 1 (16:00) and Pot 2 (20:00) on 3.8-flash (T=100, S=25)
    for idx, uid in enumerate(("u1", "u2", "u3", "u4", "u5"), start=1):
        store.issue_or_get_discord_key(discord_id=f"90000{idx}", username=uid, global_name=f"Member{idx}")

    # Pot 1 (16:05 BJT): pool=25. u1 claims 20 -> 5 left; then u1 returns remaining 5 early (used 15, returned 5) -> A = 5 + 5 = 10!
    store.submit_or_update_lottery_application("900001", "pg-gemini-3.8-flash", 20, now=w1_open)
    w1_close = datetime(2026, 12, 19, 8, 35, 0, tzinfo=timezone.utc).timestamp()
    store.tick_lottery_and_audits(now=w1_close)
    with store._connect() as conn:
        conn.execute("UPDATE quota_grants SET used_valid=15 WHERE discord_id='900001'")
        conn.commit()
    ret_res = store.release_active_grant("900001", now=w1_close + 60)
    assert ret_res["returned"] == 5 and ret_res["exempt"] is True

    # Open Temporary Bonus Pot R at 18:00 BJT (UTC 10:00, between Pot 1 and Pot 2): inherits 25% + A = 25 + 10 = 35!
    r_open = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    store.admin_open_bonus_window(duration_minutes=30, label="临时加开R", now=r_open)
    st_r = store.get_portal_lottery_state(now=r_open + 10)
    flash_r = {p["id"]: p for p in st_r["pools"]}["pg-gemini-3.8-flash"]
    assert flash_r["window_pool_available"] == 35 and flash_r["rollover_from_prev"] == 10
    # u2 wins 30 in R -> leaves F = 5!
    store.submit_or_update_lottery_application("900002", "pg-gemini-3.8-flash", 30, now=r_open + 10)
    store.tick_lottery_and_audits(now=r_open + 35 * 60)

    # Pot 2 (20:05 BJT, UTC 12:05): gets 25% + F = 25 + 5 = 30! u3 wins 30 -> leaves B = 0
    w2_open = datetime(2026, 12, 19, 12, 5, 0, tzinfo=timezone.utc).timestamp()
    flash_2 = {p["id"]: p for p in store.get_portal_lottery_state(now=w2_open)["pools"]}["pg-gemini-3.8-flash"]
    assert flash_2["window_pool_available"] == 30 and flash_2["rollover_from_prev"] == 5
    store.submit_or_update_lottery_application("900003", "pg-gemini-3.8-flash", 30, now=w2_open)
    store.tick_lottery_and_audits(now=w2_open + 30 * 60)

    # Pot 3 (00:05 BJT next calendar day, UTC 16:05): gets 4th 25% chunk + B = 25 + 0 = 25! Nobody applies -> leaves C = 25
    w3_open = datetime(2026, 12, 19, 16, 5, 0, tzinfo=timezone.utc).timestamp()
    flash_3 = {p["id"]: p for p in store.get_portal_lottery_state(now=w3_open)["pools"]}["pg-gemini-3.8-flash"]
    assert flash_3["window_pool_available"] == 25
    store.tick_lottery_and_audits(now=w3_open + 30 * 60)

    # Pot 4 (10:05 BJT, UTC 2026-12-20 02:05): total ceiling 100 was already unlocked (15 + 30 + 30 + 25 = 100), so Pot 4 draws remaining all = C = 25 (no over-issuance!)
    # AND test Easter-Egg Lucky Draw:
    # - On pg-gemini-3.8-flash (pool=25): u4 applies 15 (wins 15), u5 applies 20 (loses normal draw because 10 < 20, then wins remaining 10 as Priority-1 Easter Egg!)
    # - On pg-gemini-4-carbon (pool=125, max_claim=30): u1 applies 20 (wins 20 normal -> 105 left; since u4 & u5 & u1 all hold grants now, Priority-3 gives u1 +30 Easter-Egg add-on meal!)
    w4_open = datetime(2026, 12, 20, 2, 5, 0, tzinfo=timezone.utc).timestamp()
    st4 = store.get_portal_lottery_state(now=w4_open)
    pmap4 = {p["id"]: p for p in st4["pools"]}
    assert pmap4["pg-gemini-3.8-flash"]["window_pool_available"] == 25
    assert pmap4["pg-gemini-4-carbon"]["window_pool_available"] == 125

    store.submit_or_update_lottery_application("900004", "pg-gemini-3.8-flash", 15, now=w4_open)
    store.submit_or_update_lottery_application("900005", "pg-gemini-3.8-flash", 20, now=w4_open)
    store.submit_or_update_lottery_application("900001", "pg-gemini-4-carbon", 20, now=w4_open)

    w4_close = datetime(2026, 12, 20, 2, 35, 0, tzinfo=timezone.utc).timestamp()
    store.tick_lottery_and_audits(now=w4_close)

    # Check post-Pot-4 day_settled state
    st_after = store.get_portal_lottery_state("900005", now=w4_close + 60)
    assert all(p["block_reason"] == "day_settled" and p["can_apply"] is False for p in st_after["pools"])
    u5_grant = st_after["my_status"]["active_grant"]
    assert u5_grant is not None
    # One of u4/u5 won normal draw and the other won the remaining flash pool via Priority-1 Easter Egg!
    st_u4 = store.get_portal_lottery_state("900004", now=w4_close + 60)
    u4_grant = st_u4["my_status"]["active_grant"]
    assert u4_grant is not None
    assert sorted([u4_grant["easter_egg_quota"] > 0, u5_grant["easter_egg_quota"] > 0]) == [False, True]
    assert u4_grant["granted_quota"] + u5_grant["granted_quota"] == 25

    # u1 won 20 normal + 30 Priority-3 Easter-Egg add-on on 4-carbon = 50 total (30 exempt!)
    st_u1 = store.get_portal_lottery_state("900001", now=w4_close + 60)
    u1_grant = st_u1["my_status"]["active_grant"]
    assert u1_grant["granted_quota"] == 50 and u1_grant["easter_egg_quota"] == 30

    # Arena bulletin highlights Easter-Egg winners
    arena = store.get_lottery_arena("900005", now=w4_close + 60)
    tags = {p["highlight_tag"] for p in arena["latest_settlement"]["participants"] if p["is_easter_egg"]}
    assert "彩蛋" in tags and "彩蛋加餐" in tags

    # Next PT day (BJT 16:05): Easter-Egg winner with 0 calls gets ZERO waste penalty; u1 using 20/20 normal (0/30 add-on) also gets ZERO penalty!
    with store._connect() as conn:
        conn.execute("UPDATE quota_grants SET used_valid=20 WHERE discord_id='900001' AND bucket_id='pg-gemini-4-carbon'")
        conn.commit()
    next_day_ts = datetime(2026, 12, 20, 8, 5, 0, tzinfo=timezone.utc).timestamp()
    store.tick_lottery_and_audits(now=next_day_ts)
    egg_loser_did = "900005" if u5_grant["easter_egg_quota"] > 0 else "900004"
    assert store.get_discord_user(egg_loser_did)["penalty_stacks"] == 0
    assert store.get_discord_user("900001")["penalty_stacks"] == 0


def test_round6_dbsc_disable_osid_domain_passthrough_and_clean_v1_models(tmp_path: Path, monkeypatch) -> None:
    import sys
    from fastapi.testclient import TestClient
    from gateway import gateway as gw
    from gateway.zy import local_login_script

    # 1. .bat PowerShell script disables Windows Chrome DBSC & opens universal gemini-3.8-flash temporary chat
    ps1 = local_login_script.render_windows_ps1(
        gateway_url="https://relay.example.org",
        sync_token="zysync_test",
        name_prefix="Pool",
    )
    assert "DeviceBoundSessionCredentials,BoundSessionCredentials,EnableBoundSessionCredentials" in ps1
    assert "https://aistudio.google.com/prompts/new_chat?temporary=true&model=gemini-3.8-flash" in ps1

    # 2. Domain-scoped OSID / LSID preservation into auth.json and waa-signer JSON payload
    aistudio_src = str((Path(__file__).resolve().parents[3] / "aistudio-api" / "src").resolve())
    if aistudio_src not in sys.path:
        sys.path.insert(0, aistudio_src)
    from aistudio_api.infrastructure.account.cookie_parser import (
        build_signer_cookie_payload,
        filter_minimal_cookies,
        load_cookies_from_auth_file,
        merge_cookie_records,
        parse_cookie_string,
    )

    cdp_raw = json.dumps(
        [
            {"name": "SID", "value": "sid_1", "domain": ".google.com", "path": "/", "httpOnly": False, "secure": True},
            {"name": "SAPISID", "value": "sap_1", "domain": ".google.com", "path": "/", "httpOnly": False, "secure": True},
            {"name": "__Secure-1PSID", "value": "psid_1", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": True},
            {"name": "__Secure-1PSIDTS", "value": "ts_1", "domain": ".google.com", "path": "/", "httpOnly": True, "secure": True},
            {"name": "OSID", "value": "osid_ai_1", "domain": "aistudio.google.com", "path": "/", "httpOnly": True, "secure": True},
            {"name": "__Secure-OSID", "value": "sosid_ai_1", "domain": "aistudio.google.com", "path": "/", "httpOnly": True, "secure": True},
            {"name": "LSID", "value": "lsid_acc_1", "domain": "accounts.google.com", "path": "/", "httpOnly": True, "secure": True},
        ]
    )
    state = parse_cookie_string(cdp_raw)
    auth_path = tmp_path / "auth.json"
    auth_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    # Rolling SIDCC / PSIDTS update MUST preserve OSID & domain metadata
    merged_state = merge_cookie_records(auth_path, {**load_cookies_from_auth_file(auth_path), "SIDCC": "sidcc_new"})
    auth_path.write_text(json.dumps(merged_state, ensure_ascii=False), encoding="utf-8")
    signer_json = json.loads(build_signer_cookie_payload(load_cookies_from_auth_file(auth_path), auth_file=auth_path))
    by_name = {c["name"]: c for c in signer_json["cookies"]}
    assert by_name["OSID"]["domain"] == "aistudio.google.com" and by_name["OSID"]["value"] == "osid_ai_1"
    assert by_name["__Secure-OSID"]["domain"] == "aistudio.google.com"
    assert by_name["LSID"]["domain"] == "accounts.google.com"
    assert by_name["SIDCC"]["value"] == "sidcc_new"

    # clients6.google.com RPC cookies remain strictly isolated from OSID / LSID
    rpc_cookies = filter_minimal_cookies(load_cookies_from_auth_file(auth_path))
    assert "OSID" not in rpc_cookies and "__Secure-OSID" not in rpc_cookies and "LSID" not in rpc_cookies
    assert rpc_cookies["SAPISID"] == "sap_1" and rpc_cookies["SIDCC"] == "sidcc_new"

    # 3. Clean 1:1 /v1/models for BOTH manual keys and Discord keys (Option 1A)
    store = zy_db.reset_store_for_test(tmp_path / "clean_models.db")
    manual_k = store.create_manual_key(name="自用")

    class _NoisyUpstream:
        async def aclose(self):
            return None

        async def request(self, method: str, url: str, headers=None, content=None):
            import httpx

            payload = {
                "object": "list",
                "data": [
                    {"id": "pg-gemini-4-carbon", "object": "model", "owned_by": "google-aistudio-playground"},
                    {"id": "pg-gemini-4-carbon-high", "object": "model", "owned_by": "google-aistudio-playground"},
                    {"id": "抗截断-pg-gemini-4-carbon", "object": "model", "owned_by": "google-aistudio-playground"},
                    {"id": "流式扛截断-pg-gemini-4-carbon", "object": "model", "owned_by": "google-aistudio-playground"},
                    {"id": "pg-gemini-4-carbon-缓存", "object": "model", "owned_by": "gateway-cache"},
                    {"id": "pg-gemini-4-hydrogen", "object": "model", "owned_by": "google-aistudio-playground"},
                    {"id": "pg-gemini-3.8-flash", "object": "model", "owned_by": "google-aistudio-playground"},
                    {"id": "查询额度", "object": "model", "owned_by": "egg-relay"},
                ],
            }
            return httpx.Response(200, json=payload)

    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw, "_client", _NoisyUpstream())
        resp = client.get("/v1/models", headers={"Authorization": f"Bearer {manual_k['key_value']}"})
        assert resp.status_code == 200
        ids = [m["id"] for m in resp.json()["data"]]
        assert ids == ["pg-gemini-4-carbon", "pg-gemini-4-hydrogen", "pg-gemini-3.8-flash"]


def test_round7_warm_service_probe_rtt_and_manual_loopback_ua_exemption(tmp_path: Path) -> None:
    import httpx
    from gateway.zy import mihomo_mgr

    # 1. Warm keep-alive RTT probe eliminates cold handshake inflation (e.g. cold 620ms -> warm 15ms)
    call_counts: dict[str, int] = {}

    class _FakeController:
        async def get(self, url: str, **_kw):
            return httpx.Response(200, json={"connections": []})

    class _ColdThenWarmProxy:
        async def get(self, url: str, **_kw):
            cnt = call_counts.get(url, 0) + 1
            call_counts[url] = cnt
            if cnt == 1 and "aistudio.google.com" in url:
                await asyncio.sleep(0.12)
            return httpx.Response(204, request=httpx.Request("GET", url))

    mihomo_mgr.clear_service_probe_cache()
    probed = asyncio.run(
        mihomo_mgr.probe_flclash_services(
            _FakeController(),  # type: ignore[arg-type]
            targets=["gemini"],
            proxy_client=_ColdThenWarmProxy(),  # type: ignore[arg-type]
            measure_warm_rtt=True,
        )
    )
    gem = next(s for s in probed if s["id"] == "gemini")
    assert gem["status"] == "available"
    assert call_counts["https://aistudio.google.com/generate_204"] == 2
    assert gem["delay_ms"] < 60
    mihomo_mgr.clear_service_probe_cache()

    # 2. Manual keys & local loopback ops checks do NOT pollute community observed_user_agents,
    #    while external Discord community keys are still audited and delete_observed_ua tombstones cleanly.
    store = zy_db.ZyStore(tmp_path / "ua_exempt.db")
    mkey = store.create_manual_key(name="自用")
    _, dkey = store.issue_or_get_discord_key(discord_id="777001", username="member1")

    v_manual = store.check_and_record_client_ua(mkey, "Python-urllib/3.12", client_ip="203.0.113.5")
    assert v_manual.allowed is True and v_manual.flagged is False
    v_loopback = store.check_and_record_client_ua(dkey, "Python-urllib/3.12", client_ip="127.0.0.1")
    assert v_loopback.allowed is True and v_loopback.flagged is False
    assert store.get_model_security_overview()["observed_uas"] == []
    assert store.get_discord_user("777001")["ua_flag_count"] == 0

    # External community request with Python-urllib IS flagged & recorded
    v_ext = store.check_and_record_client_ua(dkey, "Python-urllib/3.12", client_ip="198.51.100.88")
    assert v_ext.flagged is True
    assert [x["user_agent"] for x in store.get_model_security_overview()["observed_uas"]] == ["Python-urllib/3.12"]
    assert store.delete_observed_ua("Python-urllib/3.12") is True
    assert store.get_model_security_overview()["observed_uas"] == []


def test_round8_ultra_tier_protection_concurrency_slot_401_guard_and_hot_reload(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    import sys
    from unittest.mock import AsyncMock, MagicMock

    aistudio_src = str((Path(__file__).resolve().parents[3] / "aistudio-api" / "src").resolve())
    if aistudio_src not in sys.path:
        sys.path.insert(0, aistudio_src)

    from aistudio_api.api import routes_accounts
    from aistudio_api.api.state import runtime_state
    from aistudio_api.application import account_orchestrator, api_service_gemini as gemini
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.application.account_service import AccountService
    from aistudio_api.domain.errors import AuthError, SessionExpiredError
    from aistudio_api.infrastructure.account import cookie_parser
    from aistudio_api.infrastructure.account.account_store import AccountStore
    from aistudio_api.infrastructure.gateway.client import AIStudioClient, PreparedRequest
    from aistudio_api.infrastructure.gateway.session import GatewaySession
    from aistudio_api.infrastructure.waa import daemon as waa_daemon

    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "egg_data"))
    monkeypatch.setenv("AISTUDIO_DATA_DIR", str(tmp_path / "aistudio_data"))
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "rotator_v105.json"))
    acc_dir = tmp_path / "accounts_v105"
    astore = AccountStore(accounts_dir=acc_dir)
    svc = AccountService(astore)

    ultra = svc.save_account_from_cookies(
        account_id="acc_2000ultra",
        name="Ultra Main",
        email="ultra@example.test",
        storage_state={"cookies": [{"name": "SAPISID", "value": "sap_ultra"}, {"name": "SID", "value": "sid_ultra"}]},
        cookie_id="cid_u1",
        tier="Ultra",
    )
    pro1 = svc.save_account_from_cookies(
        account_id="acc_9001pro",
        name="Pro 1",
        email="pro1@example.test",
        storage_state={"cookies": [{"name": "SAPISID", "value": "sap_pro1"}, {"name": "SID", "value": "sid_pro1"}]},
        cookie_id="cid_p1",
        tier="Pro",
    )
    pro2 = svc.save_account_from_cookies(
        account_id="acc_9002pro",
        name="Pro 2",
        email="pro2@example.test",
        storage_state={"cookies": [{"name": "SAPISID", "value": "sap_pro2"}, {"name": "SID", "value": "sid_pro2"}]},
        cookie_id="cid_p2",
        tier="Pro",
    )
    rotator = AccountRotator(astore)
    session = GatewaySession()
    client = MagicMock(spec=AIStudioClient)
    client.session = session

    from aistudio_api.infrastructure.gateway import model_defaults

    model_defaults.invalidate_config_cache()
    monkeypatch.setattr(runtime_state, "account_service", svc)
    monkeypatch.setattr(runtime_state, "rotator", rotator)
    monkeypatch.setattr(runtime_state, "client", client)
    monkeypatch.setattr(
        model_defaults,
        "get_configured_rotator_settings",
        lambda: {
            "strategy": "per_model_round_robin",
            "protect_ultra_tier": True,
            "stickiness_bonus": 400,
            "stickiness_threshold": 0.8,
            "drip_penalty": 500,
            "tier_weights": {"Free": 0, "Plus": 0.5, "Pro": 1, "Ultra": 2, "Ultra_20X": 3},
            "cooldowns": {"rate_limited_short": 60, "rate_limited_drip": 300, "rate_limited_drip_extended": 600},
        },
    )

    async def _scenario() -> None:
        await svc.activate_account(ultra.id, session)

        # 1. Ultra dedicated to 4-carbon; 4-neon & 3.8-flash prefer Pro accounts and spread by in-flight count!
        c_carbon = await rotator.get_next_account(model="gemini-4-carbon")
        assert c_carbon is not None and c_carbon.id == ultra.id

        c_neon_1 = await rotator.get_next_account(model="gemini-4-neon")
        assert c_neon_1 is not None and c_neon_1.id in {pro1.id, pro2.id}
        rotator.increment_in_flight(c_neon_1.id)
        c_neon_2 = await rotator.get_next_account(model="gemini-4-neon")
        assert c_neon_2 is not None and c_neon_2.id in {pro1.id, pro2.id} and c_neon_2.id != c_neon_1.id
        rotator.decrement_in_flight(c_neon_1.id)

        # When all Pro accounts cool down, non-Ultra models cleanly spill over to Ultra
        rotator.record_restricted(pro1.id, reason="verify", hours=1.0)
        rotator.record_restricted(pro2.id, reason="verify", hours=1.0)
        c_spill = await rotator.get_next_account(model="gemini-4-neon")
        assert c_spill is not None and c_spill.id == ultra.id

        # clear_cooldown clears restricted_until too!
        rotator.clear_cooldown(pro1.id)
        rotator.clear_cooldown(pro2.id)
        assert rotator.is_account_available(pro1.id, "gemini-4-neon") is True

        # 2. Isolated SessionContext survives concurrent switch / _clear_gateway_context, and _is_prepared_binding_current stays valid
        ultra_ctx = await account_orchestrator.ensure_active_account(0, model="gemini-4-carbon")
        assert ultra_ctx is not None and ultra_ctx.cookies.get("SAPISID") == "sap_ultra"
        prep_ultra = PreparedRequest(
            url="https://example.test/rpc", headers={}, body="[]", model="models/gemini-4-carbon", ctx=ultra_ctx
        )
        await svc.activate_account(pro1.id, session)
        assert gemini._is_prepared_binding_current(prep_ultra) is True
        account_orchestrator._clear_gateway_context()
        assert ultra_ctx.cookies.get("SAPISID") == "sap_ultra"

        # Default per-account generation slots.
        active_now = 0
        peak_seen = 0

        async def _worker() -> None:
            nonlocal active_now, peak_seen
            async with account_orchestrator.acquire_account_generation_slot(ultra.id):
                active_now += 1
                peak_seen = max(peak_seen, active_now)
                await asyncio.sleep(0.02)
                active_now -= 1

        await asyncio.gather(*(_worker() for _ in range(5)))
        assert peak_seen == 4
        assert rotator.get_in_flight(ultra.id) == 0

        # 4. 401 secondary disk verification refuses to mark healthy Ultra account session_expired!
        monkeypatch.setattr(
            cookie_parser,
            "verify_makersuite_auth",
            AsyncMock(return_value=(True, 200, "")),
        )
        monkeypatch.setattr(
            svc,
            "rotate_account_cookies",
            AsyncMock(return_value={"ok": False, "status": 0}),
        )
        retried = await gemini.handle_attempt_exception(
            SessionExpiredError("HTTP 401: transient missing credential"),
            attempt=0,
            model_path="gemini-4-carbon",
            normalized_model="models/gemini-4-carbon",
            request_ctx=ultra_ctx,
            has_yielded_data=False,
        )
        assert retried is True
        u_st = rotator.get_account_stats(ultra.id)
        assert u_st is not None and u_st.session_expired is False

        # 5. Level 3 retries once with a fresh signer, then expires the failed account.
        pro2_ctx = await account_orchestrator.ensure_active_account(0, model="gemini-3.8-flash")
        assert pro2_ctx is not None
        _, target_403_id = gemini._request_account(pro2_ctx)
        assert target_403_id in {pro1.id, pro2.id}
        mgr = gemini.Auth403RetryManager()
        err_403 = AuthError("HTTP 403: The caller does not have permission")
        options = dict(model="gemini-3.8-flash", client=client, request_ctx=pro2_ctx)
        assert await mgr.handle_403(err_403, **options) is True
        assert mgr.force_recreate_signer and mgr.pinned_ctx is pro2_ctx
        assert not rotator.get_account_stats(target_403_id).session_expired
        assert await mgr.handle_403(err_403, **options) is True
        assert not mgr.force_recreate_signer
        assert rotator.get_account_stats(target_403_id).session_expired
        assert svc.get_active_account().id != target_403_id
        assert not rotator.is_account_available(target_403_id, "gemini-3.8-flash")
        rotator.clear_cooldown(target_403_id, clear_auth_flags=True)
        assert rotator.is_account_available(target_403_id, "gemini-3.8-flash") is True

        # 6. reload_accounts revives stale session_expired account & prunes orphan waa_workers
        rotator.record_session_expired(pro1.id)
        assert rotator.get_account_stats(pro1.id).session_expired is True  # type: ignore[union-attr]

        fake_data_dir = tmp_path / "aistudio_data"
        workers_dir = fake_data_dir / "waa_workers"
        keep_hash = hashlib.sha256(b"sap_ultra").hexdigest()[:12]
        (workers_dir / f"acc_{keep_hash}_u0").mkdir(parents=True)
        (workers_dir / "acc_deadbeef0000_u0").mkdir(parents=True)
        monkeypatch.setattr("aistudio_api.config.resolve_data_dir", lambda: fake_data_dir)
        monkeypatch.setattr(
            "aistudio_api.infrastructure.account.account_store.AccountStore",
            lambda *a, **kw: astore,
        )

        reload_res = await routes_accounts.reload_accounts(account_service=svc, runtime_state=runtime_state)
        assert pro1.id in (reload_res.get("revived_account_ids") or [])
        assert rotator.get_account_stats(pro1.id).session_expired is False  # type: ignore[union-attr]
        assert (workers_dir / f"acc_{keep_hash}_u0").is_dir()
        assert not (workers_dir / "acc_deadbeef0000_u0").exists()
        assert waa_daemon.prune_orphan_waa_workers() == 0

    asyncio.run(_scenario())


def test_round9_v106_six_models_capacity_round_robin_and_geo_headers(
    tmp_path: Path, monkeypatch
) -> None:
    import sys
    from fastapi.testclient import TestClient
    from gateway import gateway as gw
    from gateway.zy import buckets as zy_buckets
    from gateway.zy.admin_zy_ui import ADMIN_ZY_HTML

    aistudio_src = str((Path(__file__).resolve().parents[3] / "aistudio-api" / "src").resolve())
    if aistudio_src not in sys.path:
        sys.path.insert(0, aistudio_src)

    from aistudio_api.application import gggateway_catalog
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.application.account_service import AccountService
    from aistudio_api.infrastructure.account.account_store import AccountStore
    from aistudio_api.infrastructure.account.cookie_parser import build_makersuite_headers
    from aistudio_api.infrastructure.gateway import model_defaults
    from aistudio_api.infrastructure.waa import daemon as waa_daemon

    # 1. Strictly 6 approved core models across catalog, buckets, and Admin UI
    expected_6 = [
        "pg-gemini-4-carbon",
        "pg-gemini-4-neon",
        "pg-gemini-3.1-pro-preview",
        "pg-gemini-4-hydrogen",
        "pg-gemini-helium",
        "pg-gemini-3.8-flash",
    ]
    assert [s.pg_id for s in gggateway_catalog.GGGATEWAY_BASE_MODELS] == expected_6
    assert [b["id"] for b in zy_buckets.DEFAULT_MODEL_BUCKETS] == expected_6
    for retired in ("gemini-3.6-flash", "gemini-3-flash-preview", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-robotics-er-2-preview"):
        assert gggateway_catalog.is_excluded_upstream_model(retired) is True
        assert f"pg-{retired}" not in ADMIN_ZY_HTML
    assert "/__zy/admin/pool-capacity" in ADMIN_ZY_HTML
    assert "verify_required" in ADMIN_ZY_HTML and "需网页验证" in ADMIN_ZY_HTML

    # 2. Existing DB migration retires 4 small models, exempts grants from midnight waste audit, and blocks API calls
    db_path = tmp_path / "v106_retire.db"
    store = zy_db.reset_store_for_test(db_path)
    assert [b["id"] for b in store.list_buckets()] == expected_6
    mkey = store.create_manual_key(name="tester")
    dec_retired = store.acquire_quota_slot(mkey["key_value"], "pg-gemini-3.6-flash")
    assert dec_retired.allowed is False
    assert "已下架" in dec_retired.message
    dec_ok = store.acquire_quota_slot(mkey["key_value"], "pg-gemini-3.8-flash")
    assert dec_ok.allowed is True

    # 3. Geo-profile & Firefox 152 XHR header alignment (TW proxy -> Asia/Taipei + zh-TW + Sec-Fetch-*)
    monkeypatch.setenv("AISTUDIO_TIMEZONE", "Asia/Taipei")
    monkeypatch.setenv("AISTUDIO_LOCALE", "zh-TW")
    tz_v, loc_v, lang_v = waa_daemon.resolve_proxy_geo_profile()
    assert tz_v == "Asia/Taipei" and loc_v == "zh-TW" and "zh-TW" in lang_v
    hdrs = build_makersuite_headers({"SAPISID": "sap_1", "SID": "sid_1"})
    assert hdrs["Sec-Fetch-Dest"] == "empty"
    assert hdrs["Sec-Fetch-Mode"] == "cors"
    assert hdrs["Sec-Fetch-Site"] == "same-site"
    assert hdrs["TE"] == "trailers"
    assert "zh-TW" in hdrs["Accept-Language"]

    # 4. Figure-1 aligned per_model_round_robin + concurrency slot skip + Ultra protection
    cfg_path = tmp_path / "config_v106.yaml"
    monkeypatch.setenv("AISTUDIO_CONFIG_FILE", str(cfg_path))
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "rot_v106.json"))
    model_defaults.invalidate_config_cache()
    saved_cap = model_defaults.update_pool_capacity_settings(
        {
            "resident_workers": 2,
            "max_workers": 4,
            "startup_concurrency": 2,
            "per_account_concurrency": 4,
            "strategy": "per_model_round_robin",
            "switch_max_retries": 3,
            "quota_exhausted_switch_limit": 0,
            "min_switch_interval_sec": 0,
            "queue_timeout_sec": 45,
            "protect_ultra_tier": True,
        }
    )
    assert saved_cap["per_account_concurrency"] == 4 and saved_cap["strategy"] == "per_model_round_robin"

    astore = AccountStore(accounts_dir=tmp_path / "accs_rr")
    svc = AccountService(astore)
    u1 = svc.save_account_from_cookies(account_id="acc_0ultra", name="U1", email="u1@example.test", storage_state={"cookies": [{"name": "SID", "value": "u"}]}, tier="Ultra")
    p1 = svc.save_account_from_cookies(account_id="acc_1pro", name="P1", email="p1@example.test", storage_state={"cookies": [{"name": "SID", "value": "p1"}]}, tier="Pro")
    p2 = svc.save_account_from_cookies(account_id="acc_2pro", name="P2", email="p2@example.test", storage_state={"cookies": [{"name": "SID", "value": "p2"}]}, tier="Pro")
    p3 = svc.save_account_from_cookies(account_id="acc_3pro", name="P3", email="p3@example.test", storage_state={"cookies": [{"name": "SID", "value": "p3"}]}, tier="Pro")
    rot = AccountRotator(astore)

    # Round-robin strictly cycles p1 -> p2 -> p3 -> p1 while keeping Ultra reserved for 4-carbon!
    seq = [asyncio.run(rot.get_next_account(model="gemini-4-neon")).id for _ in range(4)]  # type: ignore[union-attr]
    assert seq == [p1.id, p2.id, p3.id, p1.id]
    # Mark p2 at full concurrency (4/4) -> round-robin automatically skips p2 and picks p3!
    for _ in range(4):
        rot.increment_in_flight(p2.id)
    skipped = asyncio.run(rot.get_next_account(model="gemini-4-neon"))
    assert skipped is not None and skipped.id == p3.id
    assert asyncio.run(rot.get_next_account(model="gemini-4-carbon")).id == u1.id  # type: ignore[union-attr]

    # 5. Admin /__zy/admin/accounts verify_required badge & /__zy/admin/pool-capacity proxy contract
    class _UpstreamMock:
        async def aclose(self):
            return None

        async def get(self, url: str, headers=None, timeout=None):
            import httpx

            if url.endswith("/api/accounts"):
                return httpx.Response(200, json=[{"id": "acc_v1", "name": "V1", "email": "v1@example.test", "created_at": "", "tier": "Pro", "enabled": True}])
            if url.endswith("/rotation"):
                return httpx.Response(
                    200,
                    json={
                        "accounts": {
                            "acc_v1": {
                                "session_expired": False,
                                "today_total_requests": 2,
                                "today_total_tokens": 0,
                                "cooldown_remaining": 3500,
                                "restricted_remaining": 3500,
                                "restricted_reason": "需要身份验证: Verify at https://aistudio.google.com/verify-account",
                                "in_flight": 1,
                            }
                        }
                    },
                )
            if url.endswith("/rotation/matrix"):
                return httpx.Response(200, json={"pool_totals": {}})
            return httpx.Response(404, json={})

        async def request(self, method: str, url: str, headers=None, json=None, timeout=None, content=None):
            import httpx

            if url.endswith("/rotation/capacity"):
                cap = dict(saved_cap)
                if method == "PUT" and isinstance(json, dict):
                    cap.update(json)
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "capacity": cap,
                        "runtime": {
                            "active_accounts": 8,
                            "total_accounts": 8,
                            "max_concurrent_requests": 8 * int(cap["per_account_concurrency"]),
                            "in_flight_total": 1,
                            "active_workers": 2,
                            "proxy_timezone": "Asia/Taipei",
                            "proxy_locale": "zh-TW",
                        },
                    },
                )
            return httpx.Response(404, json={})

    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "test-v106-pw")
    monkeypatch.setattr(gw, "_LOGIN_FAILS", {})
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin.charity.example.org")
    with TestClient(gw.app, base_url="https://admin.charity.example.org", follow_redirects=False) as tc:
        monkeypatch.setattr(gw, "_client", _UpstreamMock())
        r_login = tc.post("/__gateway/login", json={"password": "test-v106-pw"})
        assert r_login.status_code == 200
        tc.headers["X-CSRF-Token"] = tc.cookies["gw_csrf"]
        r_accs = tc.get("/__zy/admin/accounts")
        assert r_accs.status_code == 200
        acc_item = r_accs.json()["accounts"][0]
        assert acc_item["health_state"] == "verification_required"
        assert acc_item["in_flight"] == 1

        r_cap = tc.put("/__zy/admin/pool-capacity", json={"per_account_concurrency": 4, "resident_workers": 2, "max_workers": 4})
        assert r_cap.status_code == 200
        assert r_cap.json()["runtime"]["max_concurrent_requests"] == 32
        assert r_cap.json()["runtime"]["proxy_timezone"] == "Asia/Taipei"


def test_round10_v107_anti_dbsc_dynamic_rotate_and_maintenance_close(
    tmp_path: Path, monkeypatch
) -> None:
    from gateway.zy import local_login_script
    from aistudio_api.infrastructure.account.cookie_parser import rotate_google_cookies

    ps1 = local_login_script.render_windows_ps1(
        gateway_url="https://charity.example.org",
        sync_token="tok_test",
    )
    assert "BoundSessionCredentialsKillSwitch" in ps1
    assert "DeviceBoundSessions," in ps1
    assert "StandardBoundSessionCredentials" in ps1
    assert "--disable-signin-scoped-device-id" in ps1
    assert "https://aistudio.google.com/prompts/new_chat?temporary=true&model=gemini-3.8-flash" in ps1
    assert "--remote-allow-origins=*" not in ps1
    assert "Firefox/152.0" not in ps1
    assert "setUserAgentOverride" not in ps1
    assert "Disable-DbscOnPages" not in ps1
    assert "Page.navigate" not in ps1
    assert "Network.enable" not in ps1

    # Verify dynamic 2-step RotateCookiesPage -> RotateCookies token extraction
    seen_bodies: list[str] = []

    def _rot_handler(req: httpx.Request) -> httpx.Response:
        if "RotateCookiesPage" in str(req.url):
            return httpx.Response(
                200,
                text="<script>init('3391827364519283746', 0.0, 0.0, 0.0, 600.0);</script>",
                headers=[("set-cookie", "__Host-GAPS=gaps_val; Path=/; Secure; HttpOnly")],
            )
        seen_bodies.append(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            text=")]}'\n[[\"identity.hfcr\",600]]",
            headers=[("set-cookie", "__Secure-1PSIDTS=fresh_ts_val; Domain=.google.com; Path=/; Secure; HttpOnly")],
        )

    cookies = {"SAPISID": "sap", "SID": "sid", "LSID": "lsid_seed", "__Secure-1PSIDTS": "old_ts"}
    async def _run_rot():
        async with httpx.AsyncClient(transport=httpx.MockTransport(_rot_handler)) as cli:
            return await rotate_google_cookies(cookies, client=cli)

    res = asyncio.run(_run_rot())
    assert res["ok"] is True and res["has_dynamic_token"] is True
    assert seen_bodies == ['[null, "3391827364519283746"]']
    assert cookies["__Secure-1PSIDTS"] == "fresh_ts_val"

    # Verify Technical Maintenance Close blocks Discord community keys & exempts pending grants while allowing manual admin keys
    store = zy_db.ZyStore(tmp_path / "maint.db")
    mkey = store.create_manual_key(name="自用")
    _, dkey = store.issue_or_get_discord_key(discord_id="999001", username="member_maint")
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO quota_grants (pt_date, window_idx, discord_id, bucket_id, granted_quota, used_valid, status, audit_status, created_at, updated_at) VALUES ('2026-12-20', 1, '999001', 'pg-gemini-3.8-flash', 40, 0, 'active', 'pending', 1, 1)"
        )
        conn.commit()
    store.set_settings({"site_maintenance_closed": "1"})
    assert store.is_maintenance_closed() is True
    dec_discord = store.acquire_quota_slot(dkey["key_value"], "pg-gemini-3.8-flash")
    assert dec_discord.allowed is False and dec_discord.status_code == 503 and dec_discord.error_type == "site_maintenance"
    dec_manual = store.acquire_quota_slot(mkey["key_value"], "pg-gemini-3.8-flash")
    assert dec_manual.allowed is True
    with store._connect() as conn:
        audit_st = conn.execute("SELECT audit_status FROM quota_grants WHERE discord_id='999001'").fetchone()[0]
    assert audit_st == "exempt_outage"







