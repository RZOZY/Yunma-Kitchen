"""Regression tests for GPT-6.3-Astra backend security hardening & Claude Opus 5.5 prism_ui UI contracts."""

from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import tarfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
_GATEWAY_DIR = _REPO_ROOT / "gateway"
_AISTUDIO_SRC = _REPO_ROOT / "aistudio-api" / "src"
for _p in (_REPO_ROOT, _GATEWAY_DIR, _AISTUDIO_SRC):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from aistudio_api.application import moon_upstream  # noqa: E402
from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw  # noqa: E402
from gateway.zy import (  # noqa: E402
    admin_zy_ui,
    backup_mgr,
    brand_assets,
    db as zy_db,
    discord_auth,
    mihomo_mgr,
    portal_ui,
    ui_theme,
)


class _CaptureHeadersUpstream:
    def __init__(self) -> None:
        self.last_headers: dict[str, str] = {}

    async def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
    ) -> httpx.Response:
        self.last_headers = {k.lower(): v for k, v in (headers or {}).items()}
        body = json.dumps(
            {
                "id": "chatcmpl-sec",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            }
        ).encode("utf-8")
        return httpx.Response(
            200,
            content=body,
            headers={"content-type": "application/json"},
            request=httpx.Request(method, url),
        )

    async def aclose(self) -> None:
        return None


def test_inbound_x_egg_header_spoofing_is_stripped(tmp_path: Path, monkeypatch) -> None:
    store = zy_db.reset_store_for_test(tmp_path / "sec_headers.db")
    store.set_settings({"lottery_mode_enabled": "0"})
    _, user_key = store.issue_or_get_discord_key(
        discord_id="700111",
        username="member1",
        global_name="Member One",
        guild_id="guild-leinai",
    )
    sample_capacity(store)
    store.grant_direct_ticket("700111", "pg-gemini-4-carbon", 5)
    cap = _CaptureHeadersUpstream()
    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw, "_client", cap)
        resp = client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {user_key['key_value']}",
                "X-Egg-Is-Admin": "1",
                "X-Egg-Discord-Id": "000000000",
                "X-Egg-Forged": "pwn",
                "X-Relay-Source": "direct-bypass",
            },
            json={"model": "pg-gemini-4-carbon", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        # Caller-supplied X-Egg-Is-Admin=1 and forged X-Egg-* MUST be stripped
        assert cap.last_headers.get("x-egg-is-admin") in (None, "0")
        assert cap.last_headers.get("x-egg-discord-id") == "700111"
        assert "x-egg-forged" not in cap.last_headers
        assert cap.last_headers.get("x-relay-source") == "sumo-gateway"


def test_csrf_same_origin_and_tls_terminated_proxy_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    store = zy_db.reset_store_for_test(tmp_path / "sec_csrf.db")
    user, _ = store.issue_or_get_discord_key(
        discord_id="700222",
        username="alice_sec",
        global_name="Alice Sec",
        guild_id="guild-leinai",
    )
    cookie_val = discord_auth.issue_portal_session(
        "700222", session_ver=int(user.get("session_ver", 1))
    )

    with TestClient(gw.app, base_url="http://yunma.example.com") as client:
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, cookie_val)

        # 1. Cross-origin browser POST -> 403 Forbidden
        r_evil = client.post(
            "/api/portal/rotate-key",
            headers={"Origin": "https://evil.attacker.example"},
        )
        assert r_evil.status_code == 403

        # 2. Cross-site Sec-Fetch-Site -> 403 Forbidden
        r_fetch_site = client.post(
            "/api/portal/rotate-key",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert r_fetch_site.status_code == 403

        # 3. TLS-terminated upstream proxy (browser Origin is https://yunma.example.com while backend sees http://) -> 200 OK
        r_tls_term = client.post(
            "/api/portal/rotate-key",
            headers={"Origin": "https://yunma.example.com"},
        )
        assert r_tls_term.status_code == 200
        payload = r_tls_term.json()
        kv = payload["key"]["key_value"] if isinstance(payload.get("key"), dict) else payload.get("key_value", "")
        assert kv.startswith("sk-egg-")

    # 4. HTTPS backend MUST reject HTTP -> HTTPS downgrade Origin
    with TestClient(gw.app, base_url="https://yunma.example.com") as https_client:
        https_client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, cookie_val)
        r_downgrade = https_client.post(
            "/api/portal/rotate-key",
            headers={"Origin": "http://yunma.example.com"},
        )
        assert r_downgrade.status_code == 403


def test_mihomo_subscription_ssrf_traversal_and_rule_injection_guards(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))

    class _DummyController:
        async def get(self, url: str, **kwargs) -> httpx.Response:
            raise AssertionError(f"SSRF guard failed to block before GET: {url}")

    dummy = _DummyController()

    async def _check_ssrf() -> None:
        for bad_url in (
            "file:///etc/passwd",
            "http://127.0.0.1:8080/api/accounts",
            "http://localhost:9090/configs",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/clash.yaml",
            "https://user:secret@sub.example.com/clash.yaml",
            "http://[::1]:8080/clash.yaml",
        ):
            with pytest.raises(ValueError):
                await mihomo_mgr.save_url_profile(dummy, bad_url)  # type: ignore[arg-type]

        # Multi-line YAML / config injection in override_rules rejected
        with pytest.raises(ValueError):
            mihomo_mgr.save_override_rules(
                ["DOMAIN-SUFFIX,anthropic.com,Proxy\nallow-lan: true"]
            )

    asyncio.run(_check_ssrf())

    # Profile ID path traversal rejected
    for bad_id in ("../escape", "..\\escape", "prof/../../etc", "CON"):
        with pytest.raises(ValueError):
            mihomo_mgr._profile_yaml_path(bad_id)


def test_backup_archive_tar_slip_symlink_and_staging_safety(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EGG_DATA_DIR", str(data_dir))

    sentinel = data_dir / "gateway" / "existing.txt"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("intact", encoding="utf-8")

    def _make_tar(entries: list[tuple[str, bytes, int]]) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, payload, ftype in entries:
                info = tarfile.TarInfo(name=name)
                if ftype == 1:  # symlink
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/etc/passwd"
                else:
                    info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload) if ftype == 0 else None)
        return buf.getvalue()

    # 1. Path traversal `../` rejected without writing earlier staged entries
    evil_traversal = _make_tar(
        [
            ("gateway/existing.txt", b"OVERWRITTEN", 0),
            ("gateway/../../escaped.txt", b"pwn", 0),
        ]
    )
    with pytest.raises(ValueError):
        backup_mgr.import_migration_tar_bytes(evil_traversal)
    assert sentinel.read_text(encoding="utf-8") == "intact"
    assert not (tmp_path / "escaped.txt").exists()

    # 2. Symlink archive member rejected
    evil_symlink = _make_tar([("gateway/link_secret", b"", 1)])
    with pytest.raises(ValueError):
        backup_mgr.import_migration_tar_bytes(evil_symlink)


def test_moon_upstream_private_opt_in_allows_cli_proxy_but_blocks_metadata_and_self_ports(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(moon_upstream, "_storage_path", lambda: tmp_path / "upstreams.json")
    monkeypatch.setattr(moon_upstream, "_upstreams_cache", None)

    # Default: local cli-proxy-api port 8317 is blocked
    monkeypatch.delenv("AISTUDIO_UPSTREAM_ALLOW_PRIVATE", raising=False)
    with pytest.raises(ValueError):
        moon_upstream._validate_upstream_url("http://127.0.0.1:8317/v1")

    # Opt-in AISTUDIO_UPSTREAM_ALLOW_PRIVATE=1: local cli-proxy-api (:8317) allowed,
    # while cloud metadata and Egg-Relay's own internal ports (:3001, :7890, :8080, :9090) stay blocked!
    monkeypatch.setenv("AISTUDIO_UPSTREAM_ALLOW_PRIVATE", "1")
    assert moon_upstream._validate_upstream_url("http://127.0.0.1:8317/v1") == "http://127.0.0.1:8317/v1"
    for blocked in (
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://127.0.0.1:8080/v1",
        "http://127.0.0.1:3001/v1",
        "http://127.0.0.1:9090",
        "http://localhost:7890",
    ):
        with pytest.raises(ValueError):
            moon_upstream._validate_upstream_url(blocked)


def test_prism_ui_design_tokens_zero_emoji_and_admin_no_header_overlap() -> None:
    # 1. prism_ui 5-level surface hierarchy & LiquidGlass tokens in ui_theme.py
    css = ui_theme.THEME_SHARED_CSS
    for token in (
        "--surface-lowest",
        "--surface-low",
        "--surface:",
        "--surface-high",
        "--surface-highest",
        "--outline-variant",
        "--glass-bg",
        "--shadow-seg",
    ):
        assert token in css, f"Missing prism_ui token: {token}"
    assert "跟随系统" not in ui_theme.THEME_SWITCHER_HTML
    assert "prefers-color-scheme" not in css

    # 2. Zero colorful bitmap emojis in both Portal and Admin consoles
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF]")
    assert emoji_re.search(portal_ui.PORTAL_HTML) is None
    assert emoji_re.search(admin_zy_ui.ADMIN_ZY_HTML) is None

    # 3. Portal Figure 1 fix: NO leading icon/marker (<svg or emoji) inside .p-nav-btn items
    nav_btns = re.findall(
        r'<button[^>]*class="[^"]*\bp-nav-btn\b[^"]*"[^>]*>(.*?)</button>',
        portal_ui.PORTAL_HTML,
        flags=re.DOTALL,
    )
    assert len(nav_btns) >= 8  # 4 desktop sidebar + 4 mobile dock buttons
    for btn_inner in nav_btns:
        assert "<svg" not in btn_inner, f"Portal nav item should have no leading icon marker: {btn_inner}"

    # 4. Admin 9-item sidebar order, user management, and removal of legacy UI elements
    assert "addAccountSection" in admin_zy_ui.ADMIN_ZY_HTML
    assert "用户管理" in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/primary-roles" in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/accounts/probe-pong" in admin_zy_ui.ADMIN_ZY_HTML
    assert "客户端观测" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "全部密钥" not in admin_zy_ui.ADMIN_ZY_HTML
    # The bundled blacklist.css still mentions the retired label in a comment.
    admin_without_comments = re.sub(r"/\*.*?\*/", "", admin_zy_ui.ADMIN_ZY_HTML, flags=re.DOTALL)
    assert "风险黑名单" not in admin_without_comments
    main_html = admin_zy_ui.ADMIN_ZY_HTML.split("<main", 1)[1].split("</main>", 1)[0]
    assert "<h2" not in main_html
    for removed_label in ("日常管理", "监控与运维", "一键无痛迁机包", "modalFcServices"):
        assert removed_label not in admin_zy_ui.ADMIN_ZY_HTML, f"Obsolete UI element still present: {removed_label}"
    expected_nav_order = [
        "账号蓄池", "用户管理", "模型配额", "站点设置", "FLClash",
        "VPS监控", "调用日志", "用户审计", "管理员后台",
    ]
    sidebar_html = admin_zy_ui.ADMIN_ZY_HTML.split('<nav class="sidebar"', 1)[1].split("</nav>", 1)[0]
    nav_main = sidebar_html.split('<div class="nav-main">', 1)[1].split("</div>", 1)[0]
    assert re.findall(r"<span>([^<]+)</span>", nav_main) == expected_nav_order

    # 5. FlClash dashboard, dual-VPS history, batch user actions, and Portal 6-color accent
    assert 'data-ppage="records"' in portal_ui.PORTAL_HTML
    assert "/api/portal/records" in portal_ui.PORTAL_HTML
    assert "accent-dot" in portal_ui.PORTAL_HTML
    assert "/terms" in portal_ui.PORTAL_HTML and "/privacy" in portal_ui.PORTAL_HTML
    assert "fcSvcDash" in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/mihomo/services/probe" in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/vps/history" in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/discord-users/batch" in admin_zy_ui.ADMIN_ZY_HTML
    assert '<select id="lot_enabled">' not in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/lottery/windows/" in admin_zy_ui.ADMIN_ZY_HTML

    # 6. Shared cat PNG, retired UI elements, no AAS_CFG, Beijing time, and concise headings
    assert brand_assets.EMPTY_CAT_PNG in ui_theme.FAVICON_LINK_HTML
    assert brand_assets.EMPTY_CAT_PNG in css
    for removed in ("taglineSettingCard", "set_site_tagline", "siteTagline", "adm-mob-top"):
        assert removed not in admin_zy_ui.ADMIN_ZY_HTML
        assert removed not in portal_ui.PORTAL_HTML
    assert "<img " in ui_theme.SLEEPY_CAT_SVG and "data:image/png;base64," in ui_theme.SLEEPY_CAT_SVG
    assert "<svg" not in ui_theme.SLEEPY_CAT_SVG
    assert "AAS_CFG" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "太平洋" not in portal_ui.PORTAL_HTML and "太平洋" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "北京时间" in portal_ui.PORTAL_HTML
    for concise in ("本地抓号", "导入 Cookie", "摇号调控"):
        assert concise in admin_zy_ui.ADMIN_ZY_HTML, f"Missing concise heading: {concise}"
    assert "四锅调控" not in admin_zy_ui.ADMIN_ZY_HTML

    # 7. Round-3 Polish, Arena & Primary/Hot-Standby Contracts
    assert "+ 本机指纹" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "+ 硬件密钥" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "/__zy/admin/cluster/primary" in admin_zy_ui.ADMIN_ZY_HTML
    assert "startMonitorPoll" in admin_zy_ui.ADMIN_ZY_HTML
    assert "群友" not in portal_ui.PORTAL_HTML and "群友" not in admin_zy_ui.ADMIN_ZY_HTML
    for ppage in ("lottery", "arena", "ticket", "connect", "profile"):
        assert f'data-ppage="{ppage}"' in portal_ui.PORTAL_HTML
    assert "/api/portal/lottery/arena" in portal_ui.PORTAL_HTML
    assert "p-page-arena" in portal_ui.PORTAL_HTML and "p-page-profile" in portal_ui.PORTAL_HTML
    for tip in re.findall(r'data-tip="([^"]*)"', portal_ui.PORTAL_HTML + admin_zy_ui.ADMIN_ZY_HTML):
        if "预先" in tip or "禁入" in tip or "预设" in tip:
            continue
        assert len(tip) <= 28, f"Tooltip too verbose ({len(tip)} chars): {tip}"

    from gateway.zy.local_login_script import render_windows_bat

    bat = render_windows_bat(
        gateway_url="https://admin.charity.example.org",
        sync_token="zysync_test_token_12345",
        name_prefix="雲猫小锅饭",
    )
    assert "-EncodedCommand" not in bat
    assert "::B64:" in bat
    assert max(len(line) for line in bat.splitlines()) <= 200


def test_admin_mobile_tree_menu() -> None:
    html = admin_zy_ui.ADMIN_ZY_HTML
    for element_id in ("admTreeMenu", "admTreeBaseBtn", "admTreeStack"):
        assert html.count(f'id="{element_id}"') == 1
    assert "scaleX(-1)" in html
    assert "is-peeking" in html
    # The desktop toggle also uses this path. Check the mobile actions icon specifically.
    assert 'd="M4 6h16M4 12h16M4 18h16"' in html.split("const ADM_TREE_ICONS", 1)[1].split("};", 1)[0]

    schema = re.search(r"\bADM_TREE_SCHEMA\s*=\s*\[(.*?)\]\s*;", html, re.DOTALL)
    assert schema, "Missing ADM_TREE_SCHEMA"
    # Labels such as 用户 appear at multiple levels, so check each node type separately.
    nodes = re.findall(r"id:\s*'(term|grp|leaf)-[^']+'[^{}]*?label:\s*'([^']+)'", schema[1])
    for kind, expected in (
        ("term", ("用户", "贡献", "管理")),
        ("grp", ("核心", "网络", "记录", "站点", "个人")),
        ("leaf", ("号池", "配额", "FLC", "VPS", "日志", "审计")),
    ):
        labels = {label for prefix, label in nodes if prefix == kind}
        assert set(expected) <= labels, f"Missing {kind} labels: {set(expected) - labels}"


def test_admin_vps_kpis_only_show_hardware() -> None:
    script = (_GATEWAY_DIR / "zy/web/admin/scripts/vps_monitor.js").read_text(encoding="utf-8")
    monitor = re.search(r"function loadMonitorTab\b(.*?)^}", script, re.MULTILINE | re.DOTALL)
    assert monitor, "Missing loadMonitorTab"
    kpis = re.search(r"getElementById\('vpsKpis'\).*?kpis\.innerHTML\s*=\s*`(.*?)`;", monitor[1], re.DOTALL)
    assert kpis, "Missing #vpsKpis rendering in loadMonitorTab"
    for removed in ("社区成员", "活跃密钥", "今日成功", "今日异常"):
        assert removed not in kpis[1]
    assert kpis[1].count('class="kpi surface"') == 4
    assert re.findall(r'<div class="lbl">([^<]+)</div>', kpis[1]) == [
        "CPU 负载", "内存占用", "磁盘占用", "实时网速 (↓ / ↑)",
    ]


def test_public_non_commercial_terms_and_privacy_endpoints(tmp_path: Path) -> None:
    zy_db.reset_store_for_test(tmp_path / "legal.db")
    with TestClient(gw.app) as client:
        r_terms = client.get("/terms")
        assert r_terms.status_code == 200
        assert "雲猫小锅饭" in r_terms.text
        assert "非商业" in r_terms.text and "Terms of Service" in r_terms.text
        assert "商业转售" in r_terms.text

        r_priv = client.get("/privacy")
        assert r_priv.status_code == 200
        assert "雲猫小锅饭" in r_priv.text
        assert "数据最小化" in r_priv.text and "Privacy Policy" in r_priv.text
        assert "guilds.members.read" in r_priv.text


def test_flclash_5_service_status_prober_with_exit_ip_region_and_cache(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    mihomo_mgr.clear_service_probe_cache()

    initial = mihomo_mgr.get_flclash_services_status()
    assert [s["id"] for s in initial] == ["gemini", "claude", "chatgpt", "discord", "google"]
    assert all(s["status"] == "pending" and s["label"] for s in initial)

    class _FakeController:
        async def get(self, url: str, **kwargs) -> httpx.Response:
            if url.endswith("/connections"):
                return httpx.Response(
                    200,
                    json={
                        "connections": [
                            {
                                "id": "c1",
                                "metadata": {"host": "www.google.com", "network": "tcp"},
                                "chains": ["TW-1-TLS", "Auto TW", "Google"],
                                "rule": "DOMAIN-SUFFIX",
                                "rulePayload": "google.com",
                            }
                        ]
                    },
                    request=httpx.Request("GET", url),
                )
            return httpx.Response(200, json={}, request=httpx.Request("GET", url))

    class _FakeProxyClient:
        async def get(self, url: str, **kwargs) -> httpx.Response:
            assert "Chrome/131" in kwargs["headers"]["User-Agent"]
            if "discord.com" in url:
                assert url == "https://discord.com/api/v10/gateway"
                return httpx.Response(200, json={"url": "wss://gateway.discord.gg"})
            if "cloudflare.com/cdn-cgi/trace" in url:
                return httpx.Response(
                    200,
                    text="ip=2001:b030:815b:ff50::ac\nloc=TW\n",
                    request=httpx.Request("GET", url),
                )
            if "chatgpt.com/cdn-cgi/trace" in url:
                return httpx.Response(
                    200,
                    text="ip=104.28.11.9\nloc=US\n",
                    request=httpx.Request("GET", url),
                )
            if "claude.ai" in url:
                return httpx.Response(403, text="blocked", request=httpx.Request("GET", url))
            if "aistudio.google.com" in url:
                raise httpx.ReadTimeout("timed out")
            return httpx.Response(204, request=httpx.Request("GET", url))

    probed = asyncio.run(
        mihomo_mgr.probe_flclash_services(
            _FakeController(),  # type: ignore[arg-type]
            targets=None,
            proxy_client=_FakeProxyClient(),  # type: ignore[arg-type]
        )
    )
    by_id = {s["id"]: s for s in probed}
    assert by_id["google"]["status"] == "available"
    assert by_id["google"]["ip"] == "2001:b030:815b:ff50::ac"
    assert by_id["google"]["region"] == "TW"
    assert by_id["google"]["node"] == "TW-1-TLS"
    assert isinstance(by_id["google"]["delay_ms"], int)

    assert by_id["chatgpt"]["status"] == "available"
    assert by_id["chatgpt"]["ip"] == "104.28.11.9"
    assert by_id["chatgpt"]["region"] == "US"

    assert by_id["claude"]["status"] == "restricted"
    assert by_id["gemini"]["status"] == "timeout"
    assert by_id["gemini"]["ip"] == ""
    assert by_id["discord"]["status"] == "available"
    assert by_id["discord"]["region"] == "TW"
    assert by_id["discord"]["ip"] == by_id["google"]["ip"]
    assert mihomo_mgr.get_flclash_services_status() == probed
    mihomo_mgr.clear_service_probe_cache()


def test_gggateway_portal_user_records_and_lottery_window_actions(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    store = zy_db.reset_store_for_test(tmp_path / "records.db")
    u1, k1 = store.issue_or_get_discord_key(
        discord_id="810001",
        username="user_one",
        global_name="User One",
        guild_id="guild-leinai",
    )
    _, k2 = store.issue_or_get_discord_key(
        discord_id="810002",
        username="user_two",
        global_name="User Two",
        guild_id="guild-leinai",
    )

    # Log 2 calls for user_one (1 success, 1 failure) and 1 call for user_two
    store.record_log(
        key_id=str(k1["id"]),
        key_name="user_one",
        discord_id="810001",
        protocol="openai",
        model="pg-gemini-4-carbon-high",
        bucket_id="pg-gemini-4-carbon",
        upstream_account="secret-upstream@gmail.com",
        status_code=200,
        duration_ms=2000.0,
        is_stream=True,
        is_cache=False,
        usage={"prompt_tokens": 1200, "completion_tokens": 400, "total_tokens": 1600},
        client_ip="203.0.113.55",
        client_ua="SillyTavern/1.12",
    )
    store.record_log(
        key_id=str(k1["id"]),
        key_name="user_one",
        discord_id="810001",
        protocol="gemini",
        model="pg-gemini-3.8-flash",
        bucket_id="pg-gemini-3.8-flash",
        upstream_account="secret-upstream@gmail.com",
        status_code=429,
        duration_ms=300.0,
        is_stream=False,
        is_cache=False,
        usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        error_type="rate_limited",
        error_message="上游繁忙",
    )
    store.record_log(
        key_id=str(k2["id"]),
        key_name="user_two",
        discord_id="810002",
        protocol="openai",
        model="pg-gemini-4-neon",
        bucket_id="pg-gemini-4-neon",
        upstream_account="other@gmail.com",
        status_code=200,
        duration_ms=1000.0,
        usage={"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
    )
    store.grant_direct_ticket(discord_id="810001", bucket_id="pg-gemini-4-carbon", quota=20)

    cookie1 = discord_auth.issue_portal_session("810001", session_ver=int(u1.get("session_ver", 1)))
    with TestClient(gw.app) as client:
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, cookie1)
        r = client.get("/api/portal/records?range=current_cycle&status=all")
        assert r.status_code == 200
        data = r.json()
        assert data["counts"] == {"all": 2, "success": 1, "failure": 1}
        assert data["stats"]["total_calls"] == 2
        assert data["stats"]["prompt_tokens"] == 1200
        assert data["stats"]["completion_tokens"] == 400
        assert data["stats"]["avg_tps"] == 200.0
        assert len(data["records"]) == 2
        # Privacy check: NEVER leak upstream Google account email or client_ip to portal user
        raw_dump = json.dumps(data, ensure_ascii=False)
        assert "secret-upstream@gmail.com" not in raw_dump
        assert "203.0.113.55" not in raw_dump
        assert "pg-gemini-4-neon" not in raw_dump  # user_two's call isolated
        assert len(data["lottery_history"]) == 1
        assert data["lottery_history"][0]["granted_quota"] == 20

        # Filter by status=failure
        r_fail = client.get("/api/portal/records?range=current_cycle&status=failure")
        assert r_fail.status_code == 200
        assert len(r_fail.json()["records"]) == 1
        assert r_fail.json()["records"][0]["status_code"] == 429

    # Verify admin single-window open_now & settle_now actions
    act = store.get_admin_lottery_activity()
    pending_win = next((w for w in act["windows"] if w["state"] != "open" and not w["settled"]), None)
    if pending_win is not None:
        res_open = store.admin_window_action(pending_win["window_idx"], "open_now", duration_minutes=20)
        assert res_open["ok"] is True
        assert res_open["activity"]["current_open_window"]["window_idx"] == pending_win["window_idx"]
        res_settle = store.admin_window_action(pending_win["window_idx"], "settle_now")
        assert res_settle["ok"] is True

