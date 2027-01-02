"""End-to-end proxy tests for OpenAI /v1 + Gemini /v1beta, bucket quota, RPM, and privacy isolation."""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

_GATEWAY_DIR = Path(__file__).resolve().parents[2]
if str(_GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(_GATEWAY_DIR))

from gateway.test_token_logs import ADMIN_HOST, MODEL, _FakeClient, _admin_key, _lease_login, _tmp_path  # noqa: E402
from gateway import gateway as gw  # noqa: E402
from gateway.zy.tests.matrix_samples import allow_tw_egress  # noqa: E402
from gateway.zy import db as zy_db  # noqa: E402


class _MockUpstreamClient:
    def __init__(self, status: int = 200, body: bytes | None = None) -> None:
        self.status = status
        self.body = body or json.dumps(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok-egg"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        ).encode("utf-8")
        self.last_url = ""
        self.last_headers: dict[str, str] = {}

    async def request(self, method: str, url: str, headers: dict[str, str] | None = None, content: bytes = b"") -> httpx.Response:
        self.last_url = url
        self.last_headers = dict(headers or {})
        return httpx.Response(
            status_code=self.status,
            content=self.body,
            headers={"content-type": "application/json"},
            request=httpx.Request(method, url),
        )

    async def aclose(self) -> None:
        return None


def test_openai_and_gemini_v1beta_quota_and_privacy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    store = zy_db.reset_store_for_test(tmp_path / "egg.db")
    store.set_settings({"admin_discord_id": "999001"})
    _, key_row = store.issue_or_get_discord_key(
        discord_id="999001",
        username="bob",
        global_name="Bob",
        guild_id="guild-leinai",
    )
    kv = key_row["key_value"]

    mock_up = _MockUpstreamClient()
    with closing(TestClient(gw.app)) as client:
        allow_tw_egress(store)
        monkeypatch.setattr(gw, "_client", mock_up)

        # 1. OpenAI /v1/chat/completions -> deducts 1 from 4C
        r1 = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {kv}"},
            json={"model": "gemini-4-carbon-high", "messages": [{"role": "user", "content": "private-secret-prompt"}]},
        )
        assert r1.status_code == 200

        # 2. Gemini native /v1beta/models/...:generateContent?key=... -> strips downstream key param & deducts 1 from 4N
        mock_up.body = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "gemini-ok"}]}}]}
        ).encode("utf-8")
        r2 = client.post(
            f"/v1beta/models/gemini-4-neon:generateContent?key={kv}&alt=json",
            json={"contents": [{"parts": [{"text": "hello neon"}]}]},
        )
        assert r2.status_code == 200
        assert "key=" not in mock_up.last_url
        assert "alt=json" in mock_up.last_url

        # 3. Upstream 500 error -> MUST NOT deduct quota on Helium
        mock_up.status = 500
        mock_up.body = b'{"error":{"message":"upstream boom"}}'
        r3 = client.post(
            "/v1/chat/completions",
            headers={"x-api-key": kv},
            json={"model": "gemini-helium", "messages": [{"role": "user", "content": "fail test"}]},
        )
        assert r3.status_code == 500

    snap = store.get_quota_snapshot_for_key(key_row)
    bmap = {b["id"]: b for b in snap["buckets"]}
    assert bmap["pg-gemini-4-carbon"]["used"] == 1 and bmap["pg-gemini-4-carbon"]["remaining"] == zy_db.UNLIMITED
    assert bmap["pg-gemini-4-neon"]["used"] == 1 and bmap["pg-gemini-4-neon"]["remaining"] == zy_db.UNLIMITED
    assert bmap["pg-gemini-helium"]["used"] == 0 and bmap["pg-gemini-helium"]["remaining"] == zy_db.UNLIMITED

    # Strict privacy check: zero payloads stored in DB
    logs = store.query_logs(key_id=key_row["key_id"], include_payload=True)
    assert len(logs) == 3
    assert all(l["request_payload"] is None and l["response_payload"] is None for l in logs)


def test_disconnect_while_reading_body():
    import asyncio
    from starlette.requests import Request

    async def receive():
        return {"type": "http.disconnect"}

    request = Request({"type": "http", "method": "POST"}, receive)
    assert asyncio.run(gw.proxy(request, "v1/chat/completions")).status_code == 499


def test_delayed_nonstream_preserves_status(tmp_path, monkeypatch):
    import asyncio

    class SlowClient(_MockUpstreamClient):
        async def request(self, *args, **kwargs):
            await asyncio.sleep(0.02)
            return await super().request(*args, **kwargs)

    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    store = zy_db.reset_store_for_test(tmp_path / "slow.db")
    store.set_settings({"admin_discord_id": "999001"})
    _, key = store.issue_or_get_discord_key(
        discord_id="999001", username="bob", global_name="Bob", guild_id="guild-leinai",
    )
    with closing(TestClient(gw.app)) as client:
        monkeypatch.setattr(gw, "GRACE", 0.001)
        allow_tw_egress(store)
        upstream = SlowClient(429, b'{"error":{"message":"queue timeout"}}')
        monkeypatch.setattr(gw, "_client", upstream)
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer " + key["key_value"]},
            json={"model": "gemini-4-carbon-high", "messages": [{"role": "user", "content": "slow"}]},
        )
        assert upstream.last_url and response.status_code == 429


# ------------------------------------------------------------------ 临时域名（方案 B）


class TestQuickTunnel(unittest.TestCase):
    def setUp(self):
        # 三个域名共用同一应用，避免重复启动时争用 gateway.lock。
        self.admin = TestClient(gw.app, base_url=ADMIN_HOST)
        self.quick = TestClient(gw.app, base_url="http://new-abc.trycloudflare.com")
        self.old = TestClient(gw.app, base_url="http://old-xyz.trycloudflare.com")
        for client in (self.admin, self.quick, self.old):
            self.addCleanup(client.close)
        self._orig_url_file = gw.QUICK_URL_FILE
        self._orig_client = gw._client
        self._orig_index = gw._token_index_cached
        gw._token_index_cached = lambda: {}
        gw.QUICK_URL_FILE = _tmp_path("current-url.txt")
        gw.QUICK_URL_FILE.write_text(
            "https://new-abc.trycloudflare.com/\n", encoding="utf-8"
        )
        gw._client = _FakeClient({"data": [{"id": MODEL}]})
        _lease_login(self.admin)

    def tearDown(self):
        gw.QUICK_URL_FILE = self._orig_url_file
        gw._client = self._orig_client
        gw._token_index_cached = self._orig_index


    def test_read_quick_url_normalizes_and_limits(self):
        self.assertEqual(gw._read_quick_url(), "https://new-abc.trycloudflare.com")
        self.assertEqual(gw._quick_host(), "new-abc.trycloudflare.com")
        # 不是 *.trycloudflare.com 一律当没配置
        gw.QUICK_URL_FILE.write_text("https://evil.example.com/", encoding="utf-8")
        self.assertEqual(gw._read_quick_url(), "")
        self.assertEqual(gw._quick_host(), "")

    def test_quick_host_allows_v1_models(self):
        self.key = _admin_key(self, "quick-friend")
        r = self.quick.get("/v1/models", headers={"Authorization": f"Bearer {self.key}"})
        self.assertEqual(r.status_code, 200)

    def test_quick_host_serves_public_portal_and_rejects_admin_paths(self):
        root = self.quick.get("/")
        portal = self.quick.get("/portal")
        self.assertEqual(root.status_code, 200)
        self.assertEqual(portal.status_code, 200)
        root_match = re.search(r"'nonce-([A-Za-z0-9_-]+)'", root.headers.get("content-security-policy", ""))
        portal_match = re.search(r"'nonce-([A-Za-z0-9_-]+)'", portal.headers.get("content-security-policy", ""))
        self.assertIsNotNone(root_match)
        self.assertIsNotNone(portal_match)
        root_nonce = root_match.group(1)
        portal_nonce = portal_match.group(1)
        self.assertTrue(root_nonce)
        self.assertTrue(portal_nonce)
        self.assertNotEqual(root_nonce, portal_nonce)
        self.assertEqual(
            root.text.replace(f'nonce="{root_nonce}"', 'nonce="__NONCE__"'),
            portal.text.replace(f'nonce="{portal_nonce}"', 'nonce="__NONCE__"'),
        )
        for path in ("/admin", "/admin/zy", "/admin-legacy", "/console", "/console/log", "/login", "/logs",
                     "/quota", "/slug", "/__gateway/logs"):
            r = self.quick.get(path)
            self.assertEqual(r.status_code, 404, path)

    def test_obsolete_quick_host_is_rejected(self):
        def assert_rejected(client):
            for response in (client.get("/v1/models"), client.post("/v1/chat/completions", json={"model": "m"})):
                with self.subTest(url=response.request.url):
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.content, b'{"error":"not found"}')
                    self.assertEqual(response.headers["content-length"], "21")
                    self.assertNotIn("set-cookie", response.headers)
                    self.assertNotIn("content-security-policy", response.headers)

        assert_rejected(self.old)
        gw.QUICK_URL_FILE.write_text("", encoding="utf-8")
        assert_rejected(self.quick)

    def test_quick_url_api_requires_login(self):
        self.admin.cookies.clear()
        r = self.admin.get("/__gateway/quick-url")
        self.assertEqual(r.status_code, 401)

    def test_quick_url_api_returns_api_url(self):
        body = self.admin.get("/__gateway/quick-url").json()
        self.assertTrue(body["success"])
        self.assertEqual(body["url"], "https://new-abc.trycloudflare.com")
        self.assertEqual(body["api_url"], "https://new-abc.trycloudflare.com/v1")

    def test_admin_quick_url_excludes_private_portal(self):
        info = self.admin.get("/__gateway/access-info").json()
        self.assertTrue(info["success"])
        self.assertTrue(info["admin_urls"])
        self.assertEqual(info["quick_portal_url"], info["quick_url"] + info["portal_path"])
        response = self.admin.get("/__gateway/quick-url")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["url"], info["quick_url"])
        self.assertNotIn(info["portal_path"], response.text)


# ------------------------------------------------------------------ /admin 原生控制台


class TestNativeAdminUi(unittest.TestCase):
    """验证原生 /admin 控制台路由与鉴权，以及网关不再重复注入 reply_tool。"""

    def test_no_inject_js_or_reply_tool_in_gateway(self):
        self.assertFalse(hasattr(gw, "INJECT_JS"))
        self.assertFalse(hasattr(gw, "reply_tool"))

    def test_admin_requires_login_and_serves_html(self):
        client = TestClient(gw.app, base_url=ADMIN_HOST)
        unauth = client.get("/admin", follow_redirects=False)
        self.assertEqual(unauth.status_code, 302)
        _lease_login(client)
        ok = client.get("/admin")
        self.assertEqual(ok.status_code, 200)
        self.assertIn("/__zy/admin/accounts", ok.text)
        self.assertNotIn("/__zy/admin/upstreams", ok.text)
        console = client.get("/admin/zy")
        self.assertEqual(console.status_code, 200)
        self.assertIn("/__zy/admin/accounts", console.text)



class TestOpenSourceOutOfBox(unittest.TestCase):
    """验证面向开源用户的 IP 直连管理、后缀规范化与缺失 cloudflared 容错。"""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, GATEWAY_ALLOW_UNLISTED_HOSTS="1"))
        self.enterContext(patch.object(gw, "GATEWAY_ADMIN_HOST", ""))

    def test_literal_ip_admin_entry_requires_login_and_blocks_cf(self):
        client = TestClient(gw.app)
        # 内网 / Tailscale / VPS IP 直连可打开登录页
        r_login = client.get("/login", headers={"host": "192.168.1.50:3001"})
        self.assertEqual(r_login.status_code, 200)
        # 未登录访问管理页面重定向登录，API 返回 401（绝不免密放行）
        r_adm = client.get(
            "/admin", headers={"host": "100.64.0.5:3001"}, follow_redirects=False
        )
        self.assertEqual(r_adm.status_code, 302)
        r_api = client.get("/__gateway/health", headers={"host": "100.64.0.5:3001"})
        self.assertEqual(r_api.status_code, 401)
        # 经过 Cloudflare 转发时不允许通过伪造 IP Host 进入后台
        r_cf = client.get(
            "/login",
            headers={"host": "192.168.1.50:3001", "cf-connecting-ip": "1.2.3.4"},
        )
        self.assertEqual(r_cf.status_code, 404)

    def test_domain_suffix_normalization(self):
        self.assertEqual(gw._normalize_domain_suffix("my.dev"), ".my.dev")
        self.assertEqual(gw._normalize_domain_suffix(".my.dev"), ".my.dev")
        self.assertEqual(gw._normalize_domain_suffix("  "), ".example.com")

    def test_quick_tunnel_missing_binary_returns_503_json(self):
        orig_exe = gw.CLOUDFLARED_EXE
        gw.CLOUDFLARED_EXE = Path("/nonexistent-dir/cloudflared-missing")

        try:
            client = TestClient(gw.app, base_url=ADMIN_HOST)
            _lease_login(client)
            r = client.post("/__gateway/quick-url/rotate")
            self.assertEqual(r.status_code, 503)
            body = r.json()
            self.assertFalse(body["success"])
            self.assertIn("cloudflared", body["message"])
        finally:
            gw.CLOUDFLARED_EXE = orig_exe


    def test_upstream_headers_override_client_auth_headers(self):
        orig = gw.UPSTREAM_API_KEY
        gw.UPSTREAM_API_KEY = "sk-internal-test"
        try:
            hdrs = gw._upstream_headers(
                {
                    "Authorization": "Bearer sk-friend",
                    "x-api-key": "sk-friend",
                    "x-goog-api-key": "sk-friend",
                    "content-type": "application/json",
                }
            )
            self.assertEqual(hdrs["Authorization"], "Bearer sk-internal-test")
            self.assertNotIn("x-api-key", hdrs)
            self.assertNotIn("x-goog-api-key", hdrs)
            self.assertEqual(hdrs["content-type"], "application/json")
        finally:
            gw.UPSTREAM_API_KEY = orig

    def test_ipv6_host_parsing_and_quick_allow_admin_toggle(self):
        class _R:
            headers = {"host": "[::1]:3001"}
        self.assertEqual(gw._host_of(_R()), "::1")

        orig_quick = gw.QUICK_ALLOW_ADMIN
        orig_url_file = gw.QUICK_URL_FILE
        gw.QUICK_URL_FILE = _tmp_path("quick-admin-url.txt")
        gw.QUICK_URL_FILE.write_text("https://adm-test.trycloudflare.com\n", encoding="utf-8")
        try:
            gw.QUICK_ALLOW_ADMIN = True
            client = TestClient(gw.app, base_url="https://adm-test.trycloudflare.com")
            self.assertEqual(client.get("/login").status_code, 200)
            self.assertEqual(client.get("/admin", follow_redirects=False).status_code, 302)
        finally:
            gw.QUICK_ALLOW_ADMIN = orig_quick
            gw.QUICK_URL_FILE = orig_url_file

    def test_removed_console_paths_never_reach_engine(self):
        from unittest import mock

        local = TestClient(gw.app, base_url="http://127.0.0.1:3001")
        public = TestClient(gw.app, base_url="https://yunmaomao.org")
        admin = TestClient(gw.app, base_url=ADMIN_HOST)
        _lease_login(admin)
        with (

            mock.patch.object(gw, "_client", new_callable=mock.AsyncMock) as engine,
        ):
            for client in (local, public, admin):
                for path in ("/upstream", "/upstream/", "/upstream/stats", "/assets/app.js"):
                    with self.subTest(host=client.base_url.host, path=path):
                        response = client.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
                        self.assertEqual(response.status_code, 404)
                        self.assertTrue(response.headers["content-type"].startswith("application/json"))
            self.assertEqual(admin.head("/upstream", follow_redirects=False).status_code, 404)
            self.assertEqual(admin.post("/upstream/api/accounts", follow_redirects=False).status_code, 404)
            self.assertEqual(engine.mock_calls, [])

    def test_admin_upstream_status_still_probes_engine(self):
        from unittest import mock

        import httpx

        admin = TestClient(gw.app, base_url=ADMIN_HOST)
        self.assertEqual(admin.get("/__gateway/upstream/status", follow_redirects=False).status_code, 401)
        _lease_login(admin)
        with (

            mock.patch.object(gw, "_client", new_callable=mock.AsyncMock) as engine,
        ):
            engine.get.return_value = httpx.Response(200, json={"status": "ok"})
            response = admin.get("/__gateway/upstream/status")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["reachable"])
            self.assertIn(f"{gw.UPSTREAM}/health", [call.args[0] for call in engine.get.await_args_list])

    def test_quick_tunnel_private_portal_access_and_admin_cookie(self):
        orig_quick = gw.QUICK_ALLOW_ADMIN
        orig_url_file = gw.QUICK_URL_FILE
        orig_suffix = gw.DOMAIN_SUFFIX
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        gw.QUICK_ALLOW_ADMIN = False
        gw.DOMAIN_SUFFIX = ".example.com"
        gw.QUICK_URL_FILE = _tmp_path("quick-portal-url.txt")
        gw.QUICK_URL_FILE.write_text("https://new-abc.trycloudflare.com\n", encoding="utf-8")
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "cafe0123deadbeef"

        try:
            portal_token = gw._admin_portal_token()
            self.assertEqual(portal_token, "cafe0123deadbeef")

            quick_client = TestClient(gw.app, base_url="https://new-abc.trycloudflare.com")
            # 1. 未认证朋友访问普通登录/后台或错误私密口令一律 404
            self.assertEqual(quick_client.get("/login").status_code, 404)
            self.assertEqual(quick_client.get("/admin", follow_redirects=False).status_code, 404)
            self.assertEqual(quick_client.get("/upstream/", follow_redirects=False).status_code, 404)
            self.assertEqual(quick_client.get("/portal-wrongtoken0000").status_code, 404)
            self.assertEqual(
                quick_client.post(
                    "/__gateway/login",
                    json={"password": gw._admin_password(), "portal": "wrongtoken0000"},
                ).status_code,
                404,
            )

            # 2. 私密路径返回带 portal 校验字段的登录页
            r_portal = quick_client.get(f"/portal-{portal_token}")
            self.assertEqual(r_portal.status_code, 200)
            self.assertIn("/__gateway/login", r_portal.text)
            self.assertEqual(quick_client.get(f"/portal-{portal_token}/login").status_code, 200)

            # 3. 通过私密入口提交密码登录后签发 gw_admin cookie，可访问 /admin，已移除的路径仍返回 404
            r_login = quick_client.post(
                "/__gateway/login",
                json={"password": gw._admin_password(), "portal": portal_token},
            )
            self.assertEqual(r_login.status_code, 200)
            self.assertTrue(r_login.json()["success"])
            cookie_val = quick_client.cookies.get("gw_admin")
            self.assertTrue(cookie_val)

            self.assertEqual(quick_client.get("/admin").status_code, 200)
            self.assertEqual(
                quick_client.get("/upstream/", headers={"Accept": "text/html"}, follow_redirects=False).status_code,
                404,
            )
            info = quick_client.get("/__gateway/access-info").json()
            self.assertEqual(info["portal_path"], f"/portal-{portal_token}")
            self.assertEqual(
                info["quick_portal_url"],
                f"https://new-abc.trycloudflare.com/portal-{portal_token}",
            )

            # 4. 即使携带有效管理员 cookie，旧的/未登记 trycloudflare 域名仍返回 404
            old_client = TestClient(gw.app, base_url="https://old-expired.trycloudflare.com")
            old_client.cookies.set("gw_admin", cookie_val, domain="old-expired.trycloudflare.com")
            old_client.cookies.set("zy_browser_id", quick_client.cookies["zy_browser_id"],
                                   domain="old-expired.trycloudflare.com")
            self.assertEqual(old_client.get("/admin").status_code, 404)
            self.assertEqual(old_client.get(f"/portal-{portal_token}").status_code, 404)
        finally:
            gw.QUICK_ALLOW_ADMIN = orig_quick
            gw.QUICK_URL_FILE = orig_url_file
            gw.DOMAIN_SUFFIX = orig_suffix
            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    def test_instabox_preview_domain_allowed_when_no_custom_domain_but_cf_ip_still_blocked(self):
        orig_suffix = gw.DOMAIN_SUFFIX
        try:
            gw.DOMAIN_SUFFIX = ".example.com"
            preview = TestClient(gw.app, base_url="https://3001-box.instabox.sh")
            self.assertEqual(preview.get("/login", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 200)
            self.assertEqual(
                preview.get("/admin", headers={"cf-connecting-ip": "1.2.3.4"}, follow_redirects=False).status_code,
                302,
            )

            # 字面 IP 携带 cf-connecting-ip 头部依然拦截，防代理欺骗
            self.assertEqual(
                TestClient(gw.app, base_url="http://127.0.0.1:3001")
                .get("/login", headers={"cf-connecting-ip": "1.2.3.4"})
                .status_code,
                404,
            )
            self.assertEqual(
                TestClient(gw.app, base_url="http://192.168.1.50:3001")
                .get("/login", headers={"cf-connecting-ip": "1.2.3.4"})
                .status_code,
                404,
            )

            # 若用户配置了自有域名（非 .example.com），未知外部域名回归 404
            gw.DOMAIN_SUFFIX = ".custom.dev"
            self.assertEqual(preview.get("/login", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
        finally:
            gw.DOMAIN_SUFFIX = orig_suffix

    def test_rotate_quick_tunnel_from_quick_host_delays_old_stop_and_returns_portal_url(self):
        from types import SimpleNamespace
        from unittest import mock

        orig_url_file = gw.QUICK_URL_FILE
        orig_proc = gw._QUICK_PROC
        orig_log = gw._ACTIVE_QUICK_LOG
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        gw.QUICK_URL_FILE = _tmp_path("rot-quick-url.txt")
        gw.QUICK_URL_FILE.write_text("https://old-abc.trycloudflare.com\n", encoding="utf-8")
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "1122334455667788"

        try:
            # 1. HTTP 入口层：在旧临时域名内点击切换，会传入 delay_stop=5.0 并返回新 portal_url
            quick_adm = TestClient(gw.app, base_url="https://old-abc.trycloudflare.com")
            _lease_login(quick_adm)
            with mock.patch.object(
                gw,
                "_rotate_quick_tunnel",
                return_value=("https://new-xyz.trycloudflare.com", ""),
            ) as rot_mock:
                res = quick_adm.post("/__gateway/quick-url/rotate")
            self.assertEqual(res.status_code, 200)
            rot_mock.assert_called_once_with(5.0)
            body = res.json()
            self.assertTrue(body["success"])
            self.assertTrue(body["rotated_from_quick"])
            self.assertEqual(body["url"], "https://new-xyz.trycloudflare.com")
            self.assertEqual(body["api_url"], "https://new-xyz.trycloudflare.com/v1")
            self.assertEqual(
                body["portal_url"],
                "https://new-xyz.trycloudflare.com/portal-1122334455667788",
            )

            # 2. _rotate_quick_tunnel(delay_stop=5.0) 先启动新进程、延后杀旧进程；失败时保留旧进程
            old_proc = mock.MagicMock(pid=101)
            new_proc = mock.MagicMock(pid=202)
            gw._QUICK_PROC = old_proc
            used_log = _tmp_path("rot.alt.log")

            def _fake_start(log_file=None):
                gw._QUICK_PROC = new_proc
                return True, "", used_log

            started_timers = []

            class _FakeTimer:
                def __init__(self, interval, fn, args=()):
                    self.interval = interval
                    self.fn = fn
                    self.args = args
                    self.daemon = False

                def start(self):
                    started_timers.append(self)

            with (
                mock.patch.object(gw, "_start_quick_tunnel", side_effect=_fake_start),
                mock.patch.object(gw, "_wait_quick_url", return_value="https://new-xyz.trycloudflare.com"),
                mock.patch.object(gw, "_terminate_proc") as term_mock,
                mock.patch.object(gw, "_stop_quick_tunnels") as stop_mock,
                mock.patch.object(gw.threading, "Timer", _FakeTimer),
            ):
                u, err = gw._rotate_quick_tunnel(delay_stop=5.0)
            self.assertEqual(err, "")
            self.assertEqual(u, "https://new-xyz.trycloudflare.com")
            term_mock.assert_not_called()
            stop_mock.assert_not_called()
            self.assertEqual(len(started_timers), 1)
            self.assertEqual(started_timers[0].interval, 5.0)

            # 若新隧道启动超时，仅回收新进程、不杀原有 old_proc
            gw._QUICK_PROC = old_proc
            with (
                mock.patch.object(gw, "_start_quick_tunnel", side_effect=_fake_start),
                mock.patch.object(gw, "_wait_quick_url", return_value=""),
                mock.patch.object(gw, "_terminate_proc") as term_mock2,
            ):
                u2, err2 = gw._rotate_quick_tunnel(delay_stop=5.0)
            self.assertEqual(u2, "")
            self.assertIn("20 秒内没拿到新临时地址", err2)
            term_mock2.assert_called_once_with(new_proc)
            self.assertIs(gw._QUICK_PROC, old_proc)
        finally:
            gw.QUICK_URL_FILE = orig_url_file
            gw._QUICK_PROC = orig_proc
            gw._ACTIVE_QUICK_LOG = orig_log

            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    def test_portal_login_and_cookie_work_on_preview_domain_even_with_custom_domain_suffix(self):
        orig_suffix = gw.DOMAIN_SUFFIX
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        gw.DOMAIN_SUFFIX = ".custom.dev"
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "feedface87654321"

        try:
            # 1. 朋友子域名即使带私密口令或有效 cookie 仍一律 404
            friend = TestClient(gw.app, base_url="https://friend.custom.dev")
            self.assertEqual(friend.get("/portal-feedface87654321").status_code, 404)
            _lease_login(friend)
            self.assertEqual(friend.get("/admin").status_code, 404)


            # 2. 自定义域名下，预览域名的普通 /login 保持关闭，但 /portal-<令牌>（无论是否带 cf 头）可正常登录并进 /admin
            preview = TestClient(gw.app, base_url="https://3001-box.instabox.sh")
            self.assertEqual(preview.get("/login", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(preview.get("/portal-feedface87654321").status_code, 200)
            self.assertEqual(
                preview.get("/portal-feedface87654321", headers={"cf-connecting-ip": "1.2.3.4"}).status_code,
                200,
            )
            r_login = preview.post(
                "/__gateway/login",
                headers={"cf-connecting-ip": "1.2.3.4"},
                json={"password": gw._admin_password(), "portal": "feedface87654321"},
            )
            self.assertEqual(r_login.status_code, 200)
            self.assertEqual(preview.get("/admin", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 200)
            self.assertEqual(
                preview.get(
                    "/upstream/",
                    follow_redirects=False,
                    headers={"cf-connecting-ip": "1.2.3.4", "Accept": "text/html"},
                ).status_code,
                404,
            )
        finally:
            gw.DOMAIN_SUFFIX = orig_suffix
            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    @patch.object(gw, "GATEWAY_ADMIN_HOST", "admin.custom.dev")
    def test_trusted_proxy_headers_and_portal_rate_limit_isolation(self):
        from types import SimpleNamespace

        req_local_proxy = SimpleNamespace(
            headers={"x-forwarded-for": "203.0.113.9, 10.0.0.1"},
            client=SimpleNamespace(host="127.0.0.1"),
        )
        self.assertEqual(gw._client_ip(req_local_proxy), "203.0.113.9")

        req_public_cf_spoof = SimpleNamespace(
            headers={"cf-connecting-ip": "1.2.3.4", "x-forwarded-for": "203.0.113.9"},
            client=SimpleNamespace(host="8.8.8.8"),
        )
        self.assertEqual(gw._client_ip(req_public_cf_spoof), "8.8.8.8")

        orig_fails = dict(gw._LOGIN_FAILS)
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        orig_suffix = gw.DOMAIN_SUFFIX
        gw.DOMAIN_SUFFIX = ".example.com"
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "aabbccdd11223344"
        test_ip = "198.51.100.88"
        gw._LOGIN_FAILS.pop(f"{test_ip}:login", None)
        gw._LOGIN_FAILS.pop(f"{test_ip}:portal", None)
        try:
            c = TestClient(gw.app, base_url="https://" + gw.GATEWAY_ADMIN_HOST, client=("127.0.0.1", 50000))
            for _ in range(gw._LOGIN_MAX_FAILS):
                bad = c.post(
                    "/__gateway/login",
                    headers={"cf-connecting-ip": test_ip},
                    json={"password": "wrong-password"},
                )
                self.assertEqual(bad.status_code, 401)
            locked = c.post(
                "/__gateway/login",
                headers={"cf-connecting-ip": test_ip},
                json={"password": gw._admin_password()},
            )
            self.assertEqual(locked.status_code, 429)
            self.assertIn(".admin_password", locked.text)

            # 同 IP 通过私密 /portal-<令牌> 不受 /login 错误次数连坐
            ok = c.post(
                "/__gateway/login",
                headers={"cf-connecting-ip": test_ip},
                json={"password": gw._admin_password(), "portal": "aabbccdd11223344"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["success"])
        finally:
            gw._LOGIN_FAILS.clear()
            gw._LOGIN_FAILS.update(orig_fails)
            gw.DOMAIN_SUFFIX = orig_suffix
            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    @patch.object(gw, "GATEWAY_ADMIN_HOST", "admin.custom.dev")
    def test_security_h1_h2_m1_gateway_hardening(self):
        orig_client = gw._client
        orig_suffix = gw.DOMAIN_SUFFIX
        orig_up_admin = gw.UPSTREAM_ADMIN_PASSWORD
        orig_up_key = gw.UPSTREAM_API_KEY
        upstream_calls: list[tuple[str, str]] = []

        class _SpyClient:
            async def request(self, method, url, headers=None, content=None, timeout=None):
                upstream_calls.append((method, url))

                class _Resp:
                    status_code = 200
                    headers = {"content-type": "application/json"}
                    content = b"{}"

                return _Resp()

            async def get(self, url, headers=None, timeout=None):
                return await self.request("GET", url, headers=headers, timeout=timeout)

        gw._client = _SpyClient()
        gw.UPSTREAM_API_KEY = "sk-only-inference"
        gw.UPSTREAM_ADMIN_PASSWORD = ""
        try:
            # 1. _upstream_admin_token 绝不回落复用 UPSTREAM_API_KEY
            orig_env_up_pw = os.environ.pop("GATEWAY_UPSTREAM_ADMIN_PASSWORD", None)
            orig_env_ai_pw = os.environ.pop("AISTUDIO_WEB_PASSWORD", None)
            try:
                self.assertEqual(gw._upstream_admin_token(), "")
            finally:
                if orig_env_up_pw is not None:
                    os.environ["GATEWAY_UPSTREAM_ADMIN_PASSWORD"] = orig_env_up_pw
                if orig_env_ai_pw is not None:
                    os.environ["AISTUDIO_WEB_PASSWORD"] = orig_env_ai_pw

            # 2. H1: proxy() 对 /api/*、/config、/api-keys 等全部 fail-closed 返回 404，绝不透传上游
            admin_origin = "https://" + gw.GATEWAY_ADMIN_HOST
            for base in (ADMIN_HOST, admin_origin, "https://3001-box.instabox.sh"):
                c = TestClient(gw.app, base_url=base)
                self.assertEqual(c.get("/api/accounts").status_code, 404)
                self.assertEqual(c.post("/api/accounts", json={}).status_code, 404)
                self.assertEqual(c.get("/config").status_code, 404)
                self.assertEqual(c.get("/api-keys").status_code, 404)

            gw.DOMAIN_SUFFIX = ".custom.dev"
            ext = TestClient(gw.app, base_url="https://unknown.other.org")
            self.assertEqual(ext.get("/config", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(ext.get("/api-keys", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(ext.get("/api/accounts", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(upstream_calls, [])

            # 3. H2: /api/token/ 与 /__gateway/access-info 等管理接口在 127.0.0.1 Host 下无 Cookie 返回 401
            local = TestClient(gw.app, base_url="http://127.0.0.1:3001", client=("203.0.113.5", 50000))
            self.assertEqual(local.get("/api/token/").status_code, 401)
            self.assertEqual(local.post("/api/token/", json={"name": "hack"}).status_code, 401)
            self.assertEqual(local.get("/__gateway/access-info").status_code, 401)
            self.assertEqual(local.get("/__gateway/cache").status_code, 401)
            # 轻量探活 /healthz 允许放行且无敏感信息
            hz = local.get("/healthz")
            self.assertEqual(hz.status_code, 200)
            self.assertEqual(hz.json(), {"ok": True})

            # 4. M1: 直连公网 IP 伪造 CF-Connecting-IP 不能绕过登录限流
            gw.DOMAIN_SUFFIX = ".example.com"
            orig_fails = dict(gw._LOGIN_FAILS)
            gw._LOGIN_FAILS.pop("198.51.100.77:login", None)
            try:
                pub = TestClient(gw.app, base_url=admin_origin, client=("198.51.100.77", 50000))
                for idx in range(gw._LOGIN_MAX_FAILS):
                    r_bad = pub.post(
                        "/__gateway/login",
                        headers={"cf-connecting-ip": f"10.0.0.{idx + 1}"},
                        json={"password": "bad"},
                    )
                    self.assertEqual(r_bad.status_code, 401)
                r_lock = pub.post(
                    "/__gateway/login",
                    headers={"cf-connecting-ip": "10.0.0.99"},
                    json={"password": gw._admin_password()},
                )
                self.assertEqual(r_lock.status_code, 429)
            finally:
                gw._LOGIN_FAILS.clear()
                gw._LOGIN_FAILS.update(orig_fails)

            # 5. M1: HTTPS 下签发 Secure Cookie（gw_admin + gw_csrf）及跨子域 CSRF 拦截
            gw.DOMAIN_SUFFIX = ".custom.dev"
            adm = TestClient(gw.app, base_url=admin_origin, client=("127.0.0.1", 50000))
            r_ok = adm.post("/__gateway/login", json={"password": gw._admin_password()})
            self.assertEqual(r_ok.status_code, 200)
            set_cookies = r_ok.headers.get_list("set-cookie")
            self.assertTrue(any("gw_admin=" in c and "Secure" in c and "HttpOnly" in c for c in set_cookies))
            csrf_val = adm.cookies.get("gw_csrf")
            self.assertTrue(csrf_val)

            # 跨子域 / 跨站 POST 缺少 X-CSRF-Token 或带错 Origin / Sec-Fetch-Site 一律 403
            self.assertEqual(
                adm.post(
                    "/api/token/",
                    headers={"Origin": "https://friend.custom.dev", "Sec-Fetch-Site": "same-site"},
                    json={"name": "csrf"},
                ).status_code,
                403,
            )
            self.assertEqual(
                adm.post("/api/token/", json={"name": "missing-csrf"}).status_code,
                403,
            )
            ok_tok = adm.post(
                "/api/token/",
                headers={
                    "Origin": "https://admin.custom.dev",
                    "Sec-Fetch-Site": "same-origin",
                    "X-CSRF-Token": csrf_val,
                },
                json={"name": "legit"},
            )
            self.assertEqual(ok_tok.status_code, 200)
            tid = ok_tok.json()["data"]["id"]
            self.assertEqual(
                adm.delete(
                    f"/api/token/{tid}",
                    headers={
                        "Origin": "https://admin.custom.dev",
                        "Sec-Fetch-Site": "same-origin",
                        "X-CSRF-Token": csrf_val,
                    },
                ).status_code,
                200,
            )
        finally:
            gw._client = orig_client
            gw.DOMAIN_SUFFIX = orig_suffix
            gw.UPSTREAM_ADMIN_PASSWORD = orig_up_admin
            gw.UPSTREAM_API_KEY = orig_up_key
