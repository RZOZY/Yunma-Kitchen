"""Regression tests for GPT-6.3-Astra backend security hardening & Claude Opus 5.5 prism_ui UI contracts."""

from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, fromstring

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
from gateway import gateway as gw  # noqa: E402
from gateway.zy import (  # noqa: E402
    admin_zy_ui,
    backup_mgr,
    brand_assets,
    csp,
    db as zy_db,
    discord_auth,
    legal_pages,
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


def _sample_capacity(store):
    store.save_matrix_snapshots({
        b["id"]: dict(limit=500, remaining=500, effective_remaining=500, settled_effective_remaining=500,
                      available_lanes=30, available_accounts=30)
        for b in store.list_buckets() if b["enabled"]
    }, shared_paid_non4c_lanes=30, free_helium_lanes=3)


@pytest.fixture
def chat_key(tmp_path: Path, monkeypatch) -> str:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    store = zy_db.reset_store_for_test(tmp_path / "sec_headers.db")
    store.set_settings({"site_maintenance_closed": "0"})

    async def verified_tw(client, store):
        state = mihomo_mgr.sticky_state(store)
        assert state.verified("TW Fixed 1", "TW|台湾", state.config_stamp())

    monkeypatch.setattr(mihomo_mgr, "maybe_run_sticky_failover", verified_tw)
    asyncio.run(verified_tw(None, store))
    _, user_key = store.issue_or_get_discord_key(
        discord_id="700111",
        username="member1",
        global_name="Member One",
        guild_id="guild-leinai",
    )
    _sample_capacity(store)
    store.grant_direct_ticket("700111", "pg-gemini-4-carbon", 5)
    return user_key["key_value"]


def test_inbound_x_egg_header_spoofing_is_stripped(chat_key: str, monkeypatch) -> None:
    cap = _CaptureHeadersUpstream()
    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw, "_client", cap)
        resp = client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {chat_key}",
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
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://yunma.example.com")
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


def test_portal_me_prefs_subject_is_private_and_stable_per_member(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    store = zy_db.reset_store_for_test(tmp_path / "prefs.db")
    _sample_capacity(store)
    first, second = "700111222333444555", "700111222333444556"
    members = {first: "private_handle_one", second: "private_handle_two"}
    for did, username in members.items():
        store.issue_or_get_discord_key(
            discord_id=did, username=username, global_name="Same Name", guild_id="guild-leinai"
        )

    def read_subject(client: TestClient, did: str, *, banned: bool = False) -> str:
        user = store.get_discord_user(did)
        cookie = discord_auth.issue_portal_session(did, session_ver=int(user["session_ver"]))
        client.cookies.set(discord_auth.PORTAL_COOKIE_NAME, cookie)
        response = client.get("/api/portal/me")
        assert response.status_code == 200
        for private in ('"discord_id"', '"username"', *members, *members.values()):
            assert private not in response.text
        data = response.json()
        assert data["logged_in"] is True
        assert (data["user_state"] == "banned") is banned
        subject = data["user"]["prefs_subject"]
        assert re.fullmatch(r"u_[0-9a-f]{16}", subject)
        return subject

    with TestClient(gw.app) as client:
        original = read_subject(client, first)
        old_key = store.get_discord_key(first)["key_value"]
        rotated = client.post("/api/portal/rotate-key", headers={"Origin": "http://testserver"})
        assert rotated.status_code == 200
        assert rotated.json()["key"]["key_value"] != old_key
        assert read_subject(client, first) == original
        store.issue_or_get_discord_key(
            discord_id=first, username=members[first], global_name="New Name", guild_id="guild-leinai"
        )
        assert store.get_discord_user(first)["global_name"] == "New Name"
        assert read_subject(client, first) == original

        other = read_subject(client, second)
        assert other != original
        store.update_discord_user(second, {"is_banned": True})
        assert read_subject(client, second, banned=True) == other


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


_PORTAL_PAGES = {
    "大厅": [("摇号", "lottery"), ("模型", "models"), ("指南", "guide")],
    "中心": [("票仓", "ticket"), ("我的", "profile")],
}


def _assert_sidebar_free(html: str) -> None:
    for removed in ('<nav class="p-side"', '<nav class="sidebar"', 'class="mobile-top"'):
        assert removed not in html


def test_portal_desktop_sidebar() -> None:
    assert 'data-ppage="connect"' not in portal_ui.PORTAL_HTML
    _assert_sidebar_free(portal_ui.PORTAL_HTML)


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

    # 3. Retired mobile appearance buttons and portal navigation bars
    for removed in ("admAppearBtn", "appearBtn", "p-mob-top", "p-mob-nav"):
        assert removed not in admin_zy_ui.ADMIN_ZY_HTML
        assert removed not in portal_ui.PORTAL_HTML

    # 4. Admin user management and removal of legacy UI elements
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

    # 5. FlClash dashboard, VPS history, batch user actions, and Portal 6-color accent
    assert 'id="p-page-records"' in portal_ui.PORTAL_HTML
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

    # 7. Round-3 Polish, Arena & Monitor Contracts
    assert "+ 本机指纹" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "+ 硬件密钥" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "startMonitorPoll" in admin_zy_ui.ADMIN_ZY_HTML
    assert "群友" not in portal_ui.PORTAL_HTML and "群友" not in admin_zy_ui.ADMIN_ZY_HTML
    assert "/api/portal/lottery/arena" in portal_ui.PORTAL_HTML
    assert "p-page-arena" in portal_ui.PORTAL_HTML and "p-page-profile" in portal_ui.PORTAL_HTML
    for tip in re.findall(r'data-tip="([^"]*)"', portal_ui.PORTAL_HTML + admin_zy_ui.ADMIN_ZY_HTML):
        if tip == "用 {guild_name} 显示服务器名称，用 {cycle_days} 显示周期天数":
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
    _assert_sidebar_free(admin_zy_ui.ADMIN_ZY_HTML)


@pytest.mark.parametrize(
    "html,panel_id,action_attr",
    [
        pytest.param(admin_zy_ui.ADMIN_ZY_HTML, "tab-admin-security", 'data-adm-action="logout"', id="admin"),
        pytest.param(portal_ui.PORTAL_HTML, "p-page-profile", 'data-portal-action="logout"', id="portal"),
    ],
)
def test_center_personal_panel_controls(html: str, panel_id: str, action_attr: str) -> None:
    # The desktop sidebar also contains these controls. Check the personal panel itself.
    panel = re.search(rf'<section\b[^>]*id="{panel_id}"[^>]*>(.*?)</section>', html, re.DOTALL)
    assert panel, f"Missing #{panel_id}"
    assert ui_theme.THEME_SWITCHER_HTML in panel[1]
    assert re.findall(r'data-theme-set="([^"]+)"', panel[1]) == ["light", "dark"]
    assert ui_theme.ACCENT_PICKER_HTML in panel[1]
    accents = re.findall(r'data-accent-set="([^"]+)"', panel[1])
    assert len(accents) == len(set(accents)) == 6
    assert re.search(rf'<button\b[^>]*\s{action_attr}[^>]*>\s*退出登录\s*</button>', panel[1])
    assert not re.search(r"\sonclick\s*=", panel[1], re.I)


def test_shared_tree_menu_all_viewports() -> None:
    css = re.sub(r"/\*.*?\*/", "", ui_theme.TREE_MENU_SHARED_CSS, flags=re.DOTALL)
    # Separate media blocks from unconditional rules, including multi-rule breakpoints.
    media = re.compile(r"@media\s*([^{}]+)\{((?:[^{}]|\{[^{}]*\})*)\}")
    defaults = media.sub("", css)
    rules = re.findall(r"(?:^|\})\s*\.zy-tree-menu\s*\{([^{}]*)", defaults)
    assert any(re.search(r"\bdisplay\s*:\s*block\b", rule) for rule in rules)
    assert not any(re.search(r"\bdisplay\s*:\s*none\b", rule) for rule in rules)
    for condition, body in media.findall(css):
        if re.search(r"\bmax-width\s*:", condition):
            for selectors, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
                if {"#admTreeMenu", "#portalTreeMenu"} & set(map(str.strip, selectors.split(","))):
                    assert not re.search(r"\bdisplay\s*:\s*block\b", declarations), selectors


def test_shared_tree_menu_isolated_from_login() -> None:
    js, css = ui_theme.TREE_MENU_SHARED_JS, ui_theme.TREE_MENU_SHARED_CSS
    assert "window.createZyTreeMenu" in js
    assert "window.resolveZyCenterOwner" in js
    assert ".zy-tree-menu" in css
    for html in (admin_zy_ui.ADMIN_ZY_HTML, portal_ui.PORTAL_HTML):
        assert js in html
        assert css in html
        assert "data-zy-tree-pinned-open" in html
    for marker in (
        "createZyTreeMenu", "resolveZyCenterOwner", "zy-tree-menu",
        "zy-tree-pin", "zyTreePinnedOpen", "data-zy-tree-pinned-open",
        "buildPortalTreeNodes", "buildAdminTreeNodes", "portalAdminUnlock", "admin_terminal",
        "/api/portal/", "/__zy/admin/portal-bridge", "/__zy/admin/auth/bridge-redeem",
        "/__zy/admin/auth/touch", "/__zy/admin/auth/lock", "data-zy-layout-reset",
    ):
        assert marker not in ui_theme.LOGIN_ZY_HTML
    assert re.search(r"\.zy-tree-pin(?![\w-])", css)
    assert re.search(r"(?<![\w-])zy-tree-pin(?![\w-])", js)
    assert "zyTreePinnedOpen" in js or "data-zy-tree-pinned-open" in js


def test_cross_subdomain_appearance_cookie_boot_and_resync() -> None:
    boot, widget = ui_theme.THEME_BOOT_SCRIPT, ui_theme.THEME_WIDGET_JS
    for html in (portal_ui.PORTAL_HTML, admin_zy_ui.ADMIN_ZY_HTML, ui_theme.LOGIN_ZY_HTML):
        assert boot in html.split("</head>", 1)[0] and widget in html
        assert "prefers-color-scheme" not in html
    for script in (boot, widget):
        assert "['mint', 'ocean', 'indigo', 'emerald', 'amber', 'sakura']" in script
        assert "v[0] === 'light' || v[0] === 'dark'" in script
        assert "VALID_ACCENTS.indexOf(v[1]) >= 0" in script
        assert "appearCookieDomain(location.hostname)" in script
        assert "'localhost'" in script and "indexOf(':')" in script and r"/^\d+(?:\.\d+){3}$/" in script
        # admin.charity.example.org should share only with charity.example.org.
        assert r"replace(/^(?:admin|www)\./, '')" in script
        assert "var base = 'zy_appear=' + mode + '.' + accent" in script
        assert "Path=/; Max-Age=31536000; SameSite=Lax" in script
        assert "document.cookie = base + (domain ? '; Domain=' + domain : '')" in script
        assert "location.protocol === 'https:' ? '; Secure' : ''" in script
    assert re.search(r"look = readAppearCookie\(\);\s*if \(!look\) \{\s*look = readStoredAppear\(\);"
                     r"\s*if \(look\) writeAppearCookie\(look.mode, look.accent\)", boot)
    assert "writeAppearCookie(clean, currentAccent())" in widget
    assert "writeAppearCookie(currentMode(), clean)" in widget
    assert "readAppearCookie() || readStoredAppear()" in widget
    for event in ("focus", "pageshow", "storage", "visibilitychange"):
        assert re.search(rf"addEventListener\('{event}',[^}}]*\bsyncAppear\b", widget)
    assert "syncThemeButtons(currentMode())" in widget and "syncAccentButtons(currentAccent())" in widget


def test_passkey_guidance_and_delegated_controls() -> None:
    portal, admin, login = portal_ui.PORTAL_HTML, admin_zy_ui.ADMIN_ZY_HTML, ui_theme.LOGIN_ZY_HTML
    for html in (portal, admin, login):
        assert not re.search(r"刷脸|面容|硬件密钥|本机指纹|face\s*id|设备\s*PIN", html, re.IGNORECASE)
        assert all(text in html for text in ("设备指纹", "6 位", "challenge_ticket"))
        controls = re.findall(r'<button\b[^>]*\bdata-(?:admin-unlock-action|pk-register|stepup-pk-scope|'
                              r'adm-action|login-action|pk-scope)="[^"]+"[^>]*>', html)
        assert controls and not any(re.search(r"\son\w+\s*=", tag, re.I) for tag in controls)
    for action in ("totp", "passkey"):
        assert f'data-admin-unlock-action="{action}"' in portal
    assert 'data-pk-register="platform"' in admin and 'data-pk-register="cross-platform"' not in admin
    for html in (login, admin):
        assert "rp_scope" in html and "admin_host" in html and "改用旧管理域密钥验证" in html
    assert "/__zy/admin/auth/public-options" in login and "/__zy/admin/auth/passkey/login/verify" in login


def test_management_navigation_and_idle_activity() -> None:
    portal, admin = portal_ui.PORTAL_HTML, admin_zy_ui.ADMIN_ZY_HTML
    for route in ("unlock/totp", "unlock/passkey/options", "unlock/passkey/verify", "bridge", "lock"):
        assert f"/api/portal/admin/{route}" in portal
    assert "data-portal-admin-lock" in portal and "STATE.adminTerminal.unlocked = false" in portal
    assert "portalAdminUnlocked() !== wasUnlocked" in portal and "PORTAL_TREE_CTRL.syncActive()" in portal
    assert "portalHasUnsavedChanges() && !confirm(" in portal
    assert "['appealReasonInput', 'banAppealInput']" in portal
    assert "admHasUnsavedChanges() && !confirm(" in admin
    assert "target_tab: targetTab" in portal and "target_page: targetPage" in admin
    assert re.search(r"fetch\('/auth/discord/logout',\s*\{\s*method: 'POST'", portal)
    assert "ADM_TOUCH_GAP_MS = 60000" in admin and "!e.isTrusted" in admin
    assert re.search(r"\['pointerdown', 'keydown', 'submit'\]\.forEach\([^;]*touchAdminSession", admin)
    assert admin.count("/__zy/admin/auth/touch") == 1 and "/__zy/admin/auth/session" in admin
    assert "admin_locked" in admin and 'data-adm-action="lock"' in admin
    assert 'data-zy-layout-reset="admin"' in admin


def test_shared_panel_deck_injection_and_login_isolation() -> None:
    css, js = ui_theme.PANEL_DECK_SHARED_CSS, ui_theme.PANEL_DECK_SHARED_JS
    actions = ("zy-act-hub", "zy-act-pin", "zy-act-temp")
    classes = ("zy-deck-host", "zy-deck", "zy-panel", *actions)
    for name in classes:
        assert re.search(rf"\.{name}(?![\w-])", css), f"Missing .{name} selector"
    assert re.search(r"\.zy-panel\s*\{[^}]*\sheight:\s*clamp\(440px,\s*54dvh,\s*560px\)", css)
    assert re.search(r"(?<![\w-])order\s*:\s*0\s*!\s*important\b", css)
    for name in actions:
        assert f".{name}" in js
    exports = ("ZyLayoutPrefs", "initZyPanelDeck")
    for name in exports:
        assert re.search(rf"window\.{name}\s*=", js), f"Missing window.{name} export"

    for asset in (css, js):
        assert "--zy-order" in asset
        assert asset in portal_ui.PORTAL_HTML
        assert asset in admin_zy_ui.ADMIN_ZY_HTML
        assert asset not in ui_theme.LOGIN_ZY_HTML
    for marker in (
        *classes, *exports, "--zy-order", "data-panel-code", "PANEL_DECK_SHARED_CSS", "PANEL_DECK_SHARED_JS",
    ):
        assert marker not in ui_theme.LOGIN_ZY_HTML


class _PilotPageParser(HTMLParser):
    """Keep the target section's hierarchy, including nested sections and HTML void tags."""

    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }

    def __init__(self, section_id: str) -> None:
        super().__init__()
        self.section_id = section_id
        self.root = Element("root")
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        if len(self.stack) == 1 and attributes.get("id") != self.section_id:
            return
        node = SubElement(self.stack[-1], tag, attributes)
        if tag not in self._VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if len(self.stack) > 1 and self.stack[-1].tag == tag:
            self.stack.pop()


@pytest.mark.parametrize(
    "html,section_id,surface,page_id,expected",
    [
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-lottery", "portal", "lottery",
            {
                "lot-window-status": ("portal.lottery.01", "0", "lotWindowBanner"),
                "lot-pools": ("portal.lottery.02", "1", "lotPoolsGrid"),
            },
            id="portal-lottery",
        ),
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-arena", "portal", "arena",
            {
                "arena-console": ("portal.arena.01", "0", "arenaConsoleBody"),
                "arena-peers": ("portal.arena.02", "0", "arenaPeersBody"),
            },
            id="portal-arena",
        ),
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-ticket", "portal", "ticket",
            {
                "tkt-endpoint-key": ("portal.ticket.01", "0", "userCard"),
                "tkt-active-bowl": ("portal.ticket.02", "0", "lotBowlCard"),
                "tkt-lottery-history": ("portal.ticket.03", "0", "recLotteryPane"),
            },
            id="portal-ticket",
        ),
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-models", "portal", "models",
            {
                "models-dual-axis": ("portal.models.01", "1", "modelsDualGrid"),
            },
            id="portal-models",
        ),
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-guide", "portal", "guide",
            {
                "guide-connect": ("portal.guide.01", "0", None),
                "guide-units": ("portal.guide.02", "0", "ruleHUnit"),
                "guide-audit": ("portal.guide.03", "0", "ruleReclaimAt"),
                "guide-renew": ("portal.guide.04", "0", None),
            },
            id="portal-guide",
        ),
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-records", "portal", "records",
            {
                "rec-filters": ("portal.records.01", "0", "recSearch"),
                "rec-call-list": ("portal.records.02", "1", "recList"),
            },
            id="portal-records",
        ),
        pytest.param(
            portal_ui.PORTAL_HTML, "p-page-profile", "portal", "profile",
            {
                "prof-identity": ("portal.profile.01", "0", None),
                "prof-appearance": ("portal.profile.02", "0", "portalAppearSessionCard"),
                "prof-standing-appeal": ("portal.profile.03", "0", "lotAppealCard"),
            },
            id="portal",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-admin-security", "admin", "admin-security",
            {
                "adm-appear-session": ("admin.admin-security.01", "0", "adminAppearSessionCard"),
                "adm-discord-bind": ("admin.admin-security.02", "0", "adminDiscordBindCard"),
                "adm-2fa-security": ("admin.admin-security.03", "1", "adminAuthSecurityCard"),
            },
            id="admin",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-accounts", "admin", "accounts",
            {
                "acc-pool-health": ("admin.accounts.01", "0", "accPoolBar"),
                "acc-onboard": ("admin.accounts.02", "0", "addAccountSection"),
                "acc-tier-ref": ("admin.accounts.03", "0", "tierRefTable"),
                "acc-matrix-roster": ("admin.accounts.04", "1", "matrixTable"),
            },
            id="admin-accounts",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-keys", "admin", "keys",
            {
                "usr-directory": ("admin.keys.01", "1", "dcUsersTable"),
            },
            id="admin-keys",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-quotas", "admin", "quotas",
            {
                "quo-lottery-ctl": ("admin.quotas.01", "0", "lotCtlCard"),
                "quo-buckets": ("admin.quotas.02", "0", "bucketsGrid"),
                "quo-today-items": ("admin.quotas.03", "1", "lotItemsCard"),
            },
            id="admin-quotas",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-settings", "admin", "settings",
            {
                "set-maint-ann": ("admin.settings.01", "0", "announcementSettingCard"),
                "set-gate-ui": ("admin.settings.02", "0", "gateSettingCard"),
                "set-core-oauth": ("admin.settings.03", "0", "coreOauthSettingCard"),
            },
            id="admin-settings",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-mihomo", "admin", "mihomo",
            {
                "flc-kernel": ("admin.mihomo.01", "1", "fcDashReachDot"),
                "flc-sticky-failover": ("admin.mihomo.02", "0", "fcStickyNode"),
                "flc-profiles": ("admin.mihomo.03", "0", "fcProfilesGrid"),
                "flc-service-probe": ("admin.mihomo.04", "1", "fcSvcDash"),
            },
            id="admin-mihomo",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-monitor", "admin", "monitor",
            {
                "mon-cluster": ("admin.monitor.01", "0", "peerClusterCard"),
                "mon-kpis": ("admin.monitor.02", "1", "vpsKpis"),
                "mon-history": ("admin.monitor.03", "1", "vpsHistoryCard"),
            },
            id="admin-monitor",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-logs", "admin", "logs",
            {
                "log-today": ("admin.logs.01", "1", "logsTable"),
            },
            id="admin-logs",
        ),
        pytest.param(
            admin_zy_ui.ADMIN_ZY_HTML, "tab-audit", "admin", "audit",
            {
                "aud-workspace": ("admin.audit.01", "1", "auditAppealsView"),
            },
            id="admin-audit",
        ),
    ],
)
def test_personal_panel_deck(
    html: str, section_id: str, surface: str, page_id: str, expected: dict[str, tuple[str, str, str | None]]
) -> None:
    parser = _PilotPageParser(section_id)
    parser.feed(html)
    parser.close()
    (section,) = parser.root
    assert section.tag == "section"
    (host,) = [el for el in section.iter() if "zy-deck-host" in el.get("class", "").split()]
    (deck,) = [el for el in host if "zy-deck" in el.get("class", "").split()]
    assert deck.get("data-surface") == surface
    assert deck.get("data-page-id") == page_id

    panels = [el for el in deck if "zy-panel" in el.get("class", "").split()]
    assert section.findall(".//*[@data-panel-id]") == panels
    assert section.findall(".//*[@data-panel-code]") == panels
    # Single-column layouts reset CSS order and follow the template sequence.
    assert [panel.get("data-panel-id") for panel in panels] == list(expected)
    for panel in panels:
        panel_id = panel.attrib["data-panel-id"]
        code, pin, card_id = expected[panel_id]
        assert panel.get("data-panel-code") == code, panel_id
        assert panel.get("data-default-pin") == pin, panel_id
        if card_id:
            (card,) = section.findall(f".//*[@id='{card_id}']")
            assert card in panel.iter(), f"Expected #{card_id} in {panel_id}"


def _mobile_tree_schema(html: str, prefix: str, builder: str) -> str:
    for suffix in ("TreeMenu", "TreeBaseBtn", "TreeStack"):
        assert html.count(f'id="{prefix}{suffix}"') == 1
    mount = re.search(r"window\.createZyTreeMenu\(\{(.*?)\}\);", html, re.DOTALL)
    assert mount, f"Missing {prefix} tree initialization"
    assert f"menu: '{prefix}TreeMenu'" in mount[1]
    assert f"base: '{prefix}TreeBaseBtn'" in mount[1]
    assert f"stack: '{prefix}TreeStack'" in mount[1]
    assert re.search(rf"\bnodes:\s*{builder}\s*,", mount[1])
    assert "typeof opts.nodes === 'function' ? opts.nodes()" in ui_theme.TREE_MENU_SHARED_JS
    assert "filter(n => n.enabled !== false)" in ui_theme.TREE_MENU_SHARED_JS
    schema = re.search(rf"function {builder}\(\) \{{.*?^\}}", html, re.DOTALL | re.MULTILINE)
    assert schema, f"Missing {builder}"
    return schema[0]


_ADMIN_GROUPS = [
    ("核心", [("号池", "accounts"), ("密钥", "keys"), ("票务", "quotas")]),
    ("网络", [("代理", "mihomo"), ("节点", "monitor")]),
    ("记录", [("日志", "logs"), ("审计", "audit")]),
    ("站点", [("设置", "settings")]),
]
_MERGED_CENTER = _PORTAL_PAGES["中心"] + [("安全", "admin-security")]


def _tree_leaves(children: str) -> list[tuple[str, str]]:
    return re.findall(r"id:\s*'leaf-[^']+'[^{}]*?label:\s*'([^']+)'[^{}]*?"
                      r"(?:tab|targetTab|targetPage):\s*'([^']+)'", children)


def _tree_groups(schema: str) -> list[tuple[str, list[tuple[str, str]]]]:
    # Match each group's children separately so moving a leaf across groups fails.
    groups = re.findall(
        r"id:\s*'grp-[^']+'[^{}]*?label:\s*'([^']+)'[^{}]*?children:\s*\[([^\]]*)\]", schema
    )
    return [(label, _tree_leaves(children)) for label, children in groups]


def _assert_tree_icons(schema: str, tab_icons: str = "") -> None:
    # The group assertions establish the full tab list. Only inspect each leaf's own
    # icon or its entry in the static admin map, never a sibling or parent icon.
    clean_icons = re.sub(r"/\*.*?\*/", "", tab_icons, flags=re.DOTALL)
    for _, tab in _tree_leaves(schema):
        leaf = re.search(rf"\{{[^{{}}]*\b(?:tab|targetTab|targetPage):\s*'{tab}'[^{{}}]*\}}", schema)
        assert leaf, tab
        icon = re.search(r"""\bicon:\s*(['"`])(.*?)\1""", leaf[0], re.DOTALL)
        if not icon:
            icon = re.search(
                rf"""(?:^|[,;\n])\s*['"]?{re.escape(tab)}['"]?\s*:\s*(['"`])(.*?)\1""",
                clean_icons,
                re.DOTALL,
            )
        assert icon and icon[2].strip(), f"Missing SVG icon for {tab}"
        svg = fromstring(f"<svg>{icon[2]}</svg>")
        assert any(
            (el.tag == "path" and el.get("d", "").strip())
            or el.tag in {"circle", "ellipse", "rect", "line", "polyline", "polygon"}
            for el in svg.iter()
        ), f"Empty SVG icon for {tab}"
        for el in svg.iter():
            for attr in ("fill", "stroke", "color"):
                assert el.get(attr) in (None, "none", "currentColor"), (tab, el.attrib)


def test_portal_mobile_tree_menu() -> None:
    html = portal_ui.PORTAL_HTML
    schema = _mobile_tree_schema(html, "portal", "buildPortalTreeNodes")
    assert "resolveZyCenterOwner(['user']) === 'user'" in schema
    assert "STATE.lastUser?.is_admin === true && STATE.adminTerminal" in schema
    assert "const unlocked = isAdmin && portalAdminUnlocked()" in schema
    assert "const centerInUser = !unlocked &&" in schema
    assert "children: [PORTAL_HALL_GROUP, portalCenterGroup(centerInUser, PORTAL_CENTER_LEAVES)]" in schema
    assert "if (unlocked)" in schema and "else if (isAdmin)" in schema
    assert "action: 'admin-unlock'" in schema and "openPortalAdminUnlock()" in html
    assert "resolveZyCenterOwner(['user', 'admin']) === 'admin'" in schema
    assert ("PORTAL_ADMIN_GROUPS.concat(portalCenterGroup(centerInAdmin, "
            "PORTAL_CENTER_LEAVES.concat(PORTAL_SECURITY_LEAF)))") in schema
    assert "return bridgePortalToAdmin(node.targetTab)" in html
    # The portal reuses the same personal leaves in both ownership states.
    declarations = html[html.index("const PORTAL_HALL_GROUP"):html.index(schema)]
    hall, rest = declarations.split("const PORTAL_CENTER_LEAVES")
    personal, rest = rest.split("const PORTAL_ADMIN_GROUPS")
    management, rest = rest.split("const PORTAL_SECURITY_LEAF")
    security, center = rest.split("function portalCenterGroup")
    assert "enabled, children" in center
    group = re.search(r"id:\s*'grp-center',\s*label:\s*'([^']+)'", center)
    assert group
    assert _tree_groups(hall) + [(group[1], _tree_leaves(personal))] == list(_PORTAL_PAGES.items())
    # Arena and records remain reachable through in-page tabs.
    for page, target, label in (("lottery", "arena", "博弈"), ("profile", "records", "记录")):
        section = html.split(f'id="p-page-{page}"', 1)[1].split("</section>", 1)[0]
        assert re.search(rf'data-portal-nav="{target}"[^>]*>{label}</button>', section)
    assert _tree_groups(management) == _ADMIN_GROUPS
    assert _tree_leaves(personal + security) == _MERGED_CENTER
    assert (management + security).count("action: 'admin-bridge'") == 9
    _assert_tree_icons(declarations)
    base = re.search(r'<button\b[^>]*id="portalTreeBaseBtn"[^>]*>(.*?)</button>', html, re.DOTALL)
    assert base and 'id="portalTreeDot"' in base[1]
    assert html.count('id="portalTreeDot"') == 1


def test_admin_mobile_tree_menu() -> None:
    html = admin_zy_ui.ADMIN_ZY_HTML
    schema = _mobile_tree_schema(html, "adm", "buildAdminTreeNodes")
    assert "scaleX(-1)" in html
    assert "is-peeking" in html
    # The desktop toggle also uses this path. Check the shared mobile actions icon.
    assert 'd="M4 6h16M4 12h16M4 18h16"' in ui_theme.TREE_MENU_SHARED_JS
    base = re.search(r'<button\b[^>]*id="admTreeBaseBtn"[^>]*>(.*?)</button>', html, re.DOTALL)
    assert base and 'id="admMobPeerDot"' in base[1]
    assert html.count('id="admMobPeerDot"') == 1

    # Labels such as 用户 appear at multiple levels, so check each node type separately.
    terminals = re.findall(r"id:\s*'term-[^']+'[^{}]*?label:\s*'([^']+)'", schema)
    assert terminals == ["用户", "贡献", "管理"]
    assert "resolveZyCenterOwner(['user', 'admin']) === 'admin'" in schema
    assert _tree_groups(schema) == [
        ("大厅", _PORTAL_PAGES["大厅"]),
        *_ADMIN_GROUPS,
        ("中心", _MERGED_CENTER),
    ]
    assert "navigateAdminToPortalPage(n.targetPage" in html
    assert "syncAdmDiscordBound(data.discord_bound)" in html and "ADM_TREE_CTRL.render()" in html
    assert re.search(r"id: 'term-user'[^{}]*enabled: ADM_DISCORD_BOUND", schema)
    assert re.search(r"id: 'term-contrib'[^{}]*enabled: false", schema)
    assert "resolveZyCenterOwner(['admin']) === 'admin'" in schema
    # In emergency mode the management terminal must retain only Security in Center.
    center = schema.split("id: 'grp-center'", 1)[1]
    assert "enabled: ADM_DISCORD_BOUND" in center
    for _, page in _PORTAL_PAGES["中心"]:
        assert re.search(rf"action: 'portal-page', targetPage: '{page}', enabled: ADM_DISCORD_BOUND", center)
    security = re.search(r"\{[^{}]*tab: 'admin-security'[^{}]*\}", center)
    assert security and "enabled:" not in security[0]
    assert not re.search(r"""\b(?:querySelector(?:All)?|getElementById)\s*\(\s*['"`]#?nav-""", html)
    icons = re.search(r"\bADM_TAB_ICONS\s*=\s*(?:Object\.freeze\(\s*)?\{([^{}]*)\}", html)
    _assert_tree_icons(schema, icons[1] if icons else "")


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


# V2.9.2 — keep the expected policy independent of the production builder.
_A2_CSP = (
    "default-src 'self'; script-src 'self' 'nonce-{nonce}'; script-src-attr 'none'; "
    "style-src 'self' 'nonce-{nonce}'; style-src-attr 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _response_nonce(headers) -> str:
    policy = headers["content-security-policy"]
    match = re.search(r"'nonce-([A-Za-z0-9_-]{24})'", policy)
    assert match, policy
    assert policy == _A2_CSP.format(nonce=match[1])
    return match[1]


@pytest.mark.parametrize("cache,expected", [
    (None, "no-store"),
    ("public", "no-store"),
    ("x-no-store", "no-store"),
    ('private="a,no-store,b"', "no-store"),
    ("private, NO-STORE", "private, NO-STORE"),
])
def test_csp_header_lock_and_literal_substitution(cache: str | None, expected: str) -> None:
    from zy import csp as standalone_csp

    for module in (csp, standalone_csp):
        assert module.CSP_NONCE_PLACEHOLDER == "__CSP_NONCE__"
        assert module.build_csp_header("test") == _A2_CSP.format(nonce="test")
        headers = {"CONTENT-SECURITY-POLICY": "default-src *", "X-Test": "original", "x-test": "extra"}
        if cache is not None:
            headers["CaChE-CoNtRoL"] = cache
        original = headers.copy()
        template = """<script nonce="__CSP_NONCE__">const text = '<script><style>';</script>"""
        resp = module.csp_html_response(template, status_code=201, headers=headers)
        nonce = _response_nonce(resp.headers)
        assert resp.status_code == 201 and resp.media_type == "text/html"
        assert resp.body.decode() == template.replace("__CSP_NONCE__", nonce)
        assert headers == original
        assert resp.headers.getlist("x-test") == ["extra"]
        assert resp.headers.getlist("content-security-policy") == [_A2_CSP.format(nonce=nonce)]
        assert resp.headers.getlist("cache-control") == [expected]


def test_csp_nonces_are_per_call() -> None:
    def render() -> str:
        resp = csp.csp_html_response("__CSP_NONCE__ __CSP_NONCE__")
        nonce = _response_nonce(resp.headers)
        assert resp.body.decode() == f"{nonce} {nonce}"
        assert resp.headers["cache-control"] == "no-store"
        return nonce

    nonces = [render(), render()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        nonces.extend(pool.map(lambda _: render(), range(32)))
    assert len(set(nonces)) == len(nonces)


@pytest.mark.parametrize("boot", ["init()", "<script>init()</script>", '<script nonce="__CSP_NONCE__">init()</script>'])
def test_csp_legal_boot_compatibility(monkeypatch, boot: str) -> None:
    monkeypatch.setattr(legal_pages, "THEME_BOOT_SCRIPT", f"  {boot}\n")
    html = legal_pages._page("title", "subtitle", "")
    assert html.count("<script") == 1
    assert '<script nonce="__CSP_NONCE__">init()</script>' in html
    assert html.count('<style nonce="__CSP_NONCE__">') == 2


class _PageSecurityParser(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.handlers = []
        self.nonces = {"script": [], "style": []}
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, _ in attrs:
            if name.startswith("on"):
                self.handlers.append((self.getpos(), tag, name))
        if tag in self.nonces:
            values = [value for name, value in attrs if name == "nonce"]
            self.nonces[tag].append((self.getpos()[0], values))


@pytest.mark.parametrize("html", [
    pytest.param(portal_ui.PORTAL_HTML, id="portal"),
    pytest.param(admin_zy_ui.ADMIN_ZY_HTML, id="admin"),
    pytest.param(ui_theme.LOGIN_ZY_HTML, id="login"),
    pytest.param(legal_pages.TERMS_HTML, id="terms"),
    pytest.param(legal_pages.PRIVACY_HTML, id="privacy"),
])
def test_csp_no_inline_event_attributes(html: str) -> None:
    assert not _PageSecurityParser(html).handlers


class _TemplateSourceParser(_PageSecurityParser):
    def handle_data(self, data: str) -> None:
        # HTMLParser treats inline scripts as text. Check their HTML strings too.
        if self.lasttag == "script" and "<" in data:
            offset = self.getpos()[0] - 1
            for (line, col), tag, name in _PageSecurityParser(data).handlers:
                self.handlers.append(((line + offset, col), tag, name))


def test_csp_template_scan_distinguishes_dom_bindings() -> None:
    source = """
        const online = true;
        btn.onclick = fn;
        img.onerror = fn;
        const row = '<button onclick="go()">Go</button>';
        <script>const avatar = '<img onerror="hide()">';</script>
    """
    handlers = _TemplateSourceParser(source).handlers
    assert [(tag, name) for _, tag, name in handlers] == [("button", "onclick"), ("img", "onerror")]


def test_csp_web_templates_no_inline_event_attributes() -> None:
    web = _GATEWAY_DIR / "zy" / "web"
    violations = []
    for path in sorted(web.rglob("*")):
        if path.suffix not in {".html", ".js"}:
            continue
        handlers = _TemplateSourceParser(path.read_text(encoding="utf-8")).handlers
        hits = [f"{line} <{tag}> {name}" for (line, _), tag, name in handlers]
        if hits:
            violations.append(f"{path.relative_to(web).as_posix()} ({len(hits)}) {', '.join(hits[:3])}")
    assert not violations, "\n".join(violations)


_ADMIN_ORIGIN = "https://admin.yunmaomao.org"
_PUBLIC_ORIGIN = "https://yunmaomao.org"
_PORTAL_LOGIN = "/portal-csp-test-token"


@pytest.fixture
def csp_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GATEWAY_ADMIN_PORTAL_TOKEN", "csp-test-token")
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "csp-test-password")
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "test-secret-for-csp")
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin.yunmaomao.org")
    zy_db.reset_store_for_test(tmp_path / "csp.db")
    # Skip the background services. Each request gets its own ASGI event loop.
    with closing(TestClient(gw.app, base_url=_ADMIN_ORIGIN, follow_redirects=False)) as client:
        yield client


def _login_for_csp(client: TestClient) -> None:
    response = client.post(
        gw.app.url_path_for("gateway_login"),
        headers={"Origin": _ADMIN_ORIGIN},
        json={"password": "csp-test-password"},
    )
    assert response.status_code == 200 and "gw_admin" in client.cookies, response.text


@pytest.mark.parametrize("path", [
    "/", "/portal", "/terms", "/privacy", "/login", _PORTAL_LOGIN, _PORTAL_LOGIN + "/login",
    "/admin", "/admin/zy",
])
def test_csp_html_routes(csp_client: TestClient, path: str) -> None:
    if path in {"/admin", "/admin/zy"}:
        _login_for_csp(csp_client)
    origin = _PUBLIC_ORIGIN if path in {"/", "/portal", "/terms", "/privacy"} else _ADMIN_ORIGIN
    url = origin + path
    responses = [csp_client.get(url), csp_client.get(url)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses.extend(pool.map(csp_client.get, [url, url]))

    nonces = []
    for response in responses:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-store"
        assert "__CSP_NONCE__" not in response.text
        nonces.append(_response_nonce(response.headers))
    assert len(set(nonces)) == len(responses)
    for response, nonce in zip(responses, nonces):
        for tag, entries in _PageSecurityParser(response.text).nonces.items():
            assert entries, f"No <{tag}> in {path}"
            invalid = [line for line, values in entries if values != [nonce]]
            assert not invalid, f"{path} missing or invalid <{tag}> nonce on lines {invalid}"


def test_csp_stealth_and_oauth_cookie(csp_client: TestClient) -> None:
    for path in ("/login", _PORTAL_LOGIN, _PORTAL_LOGIN + "/login", "/admin", "/admin/zy"):
        hidden = csp_client.get(_PUBLIC_ORIGIN + path)
        assert hidden.status_code == 404, path
        assert "content-security-policy" not in hidden.headers
        assert "set-cookie" not in hidden.headers
    wrong = csp_client.get("/portal-wrong-token")
    assert wrong.status_code == 404 and "content-security-policy" not in wrong.headers
    home = csp_client.get(_PUBLIC_ORIGIN + "/")
    assert home.status_code == 200 and home.cookies.get("zy_oauth_ctx")
    assert "zy_oauth_ctx" not in csp_client.get(_PUBLIC_ORIGIN + "/portal").cookies


def test_csp_admin_redirects(csp_client: TestClient) -> None:
    root = csp_client.get("/")
    assert root.status_code == 302 and root.headers["location"] == "/login"
    assert "content-security-policy" not in root.headers and "zy_oauth_ctx" not in root.cookies
    for path in ("/admin", "/admin/zy"):
        denied = csp_client.get(path)
        assert denied.status_code != 200 and "content-security-policy" not in denied.headers
    _login_for_csp(csp_client)
    for path in ("/", _PORTAL_LOGIN, _PORTAL_LOGIN + "/login"):
        redirect = csp_client.get(path)
        assert redirect.status_code == 302 and redirect.headers["location"] == "/admin"
        assert "content-security-policy" not in redirect.headers


def test_csp_admin_zy_uses_current_template(csp_client: TestClient, monkeypatch) -> None:
    from gateway.zy import routes

    _login_for_csp(csp_client)
    monkeypatch.setattr(routes, "ADMIN_ZY_HTML", '<script nonce="__CSP_NONCE__"></script>')
    response = csp_client.get("/admin/zy")
    assert response.status_code == 200
    assert response.text == f'<script nonce="{_response_nonce(response.headers)}"></script>'


def test_csp_does_not_buffer_chat_sse(chat_key: str, monkeypatch) -> None:
    async def check_stream() -> None:
        first_sent = asyncio.Event()

        class GatedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"choices":[{"index":0,"delta":{"content":"csp-first"}}]}\n\n'
                # The upstream cannot finish until the gateway flushes the first event.
                await asyncio.wait_for(first_sent.wait(), timeout=3)
                yield b"data: [DONE]\n\n"

        async def upstream(request):
            assert json.loads(request.content)["stream"] is True
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=GatedStream())

        # HTTPX collects ASGI response bodies. Observe the actual sends before that collection.
        async def observe(scope, receive, send):
            async def capture(message):
                if message["type"] == "http.response.body" and message.get("more_body"):
                    if b"csp-first" in message.get("body", b""):
                        first_sent.set()
                await send(message)

            await gw.app(scope, receive, capture)

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as mock:
            monkeypatch.setattr(gw, "_client", mock)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=observe)) as client:
                resp = await client.post(
                    "http://127.0.0.1:3001/v1/chat/completions",
                    headers={"Authorization": f"Bearer {chat_key}"},
                    json={
                        "model": "pg-gemini-4-carbon", "stream": True,
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                )
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert "content-security-policy" not in resp.headers
        assert first_sent.is_set() and "data: [DONE]" in resp.text

    asyncio.run(check_stream())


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
    _sample_capacity(store)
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
    store.tick_lottery_and_audits()
    act = store.get_admin_lottery_activity()
    pending_win = next((w for w in act["windows"] if w["state"] == "upcoming"), None)
    if pending_win is not None:
        res_open = store.admin_window_action(pending_win["window_idx"], "open_now", duration_minutes=20)
        assert res_open["ok"] is True
        assert res_open["activity"]["current_open_window"]["window_idx"] == pending_win["window_idx"]
        res_settle = store.admin_window_action(pending_win["window_idx"], "settle_now")
        assert res_settle["ok"] is True


def test_gateway_production_source_files_stay_under_1000_lines() -> None:
    """V2.9.1 modular slimming invariant: every non-test production source file under gateway/ stays < 1000 lines."""
    skip_dirs = {"tests", "__pycache__", "cache", ".pytest_cache"}
    oversized: list[tuple[str, int]] = []
    for path in sorted(_GATEWAY_DIR.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".js", ".css", ".html"}:
            continue
        rel = path.relative_to(_GATEWAY_DIR)
        if any(part in skip_dirs for part in rel.parts) or path.name.startswith("test_"):
            continue
        line_count = len(path.read_bytes().splitlines())
        if line_count >= 1000:
            oversized.append((rel.as_posix(), line_count))
    assert not oversized, f"Production files exceeding 999 lines: {oversized}"
