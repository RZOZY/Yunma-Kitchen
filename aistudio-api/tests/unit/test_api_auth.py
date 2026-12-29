import secrets
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request

from aistudio_api.api.app import app as engine_app
from aistudio_api.api import dependencies
from aistudio_api.api.dependencies import require_api_key, require_web_auth, trusted_caller
from aistudio_api.config import Settings, settings
from aistudio_api.infrastructure.gateway import model_defaults


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch):
    monkeypatch.delenv("AISTUDIO_API_KEY", raising=False)
    monkeypatch.delenv("AISTUDIO_API_KEYS", raising=False)
    monkeypatch.setattr(model_defaults, "get_configured_api_keys", set)
    monkeypatch.setattr(settings, "api_keys", frozenset())
    monkeypatch.setattr(settings, "web_password", None)


def _build_client() -> httpx.AsyncClient:
    app = FastAPI()

    @app.get("/protected", dependencies=[Depends(require_api_key)])
    async def protected():
        return {"ok": True}

    @app.get("/management", dependencies=[Depends(require_web_auth)])
    async def management():
        return {"ok": True}

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


@pytest.mark.asyncio
async def test_auth_is_disabled_without_keys_or_password():
    async with _build_client() as client:
        response = await client.get("/protected")
        assert response.status_code == 200
        assert response.json() == {"ok": True}


def test_settings_parse_env_api_keys(monkeypatch):
    monkeypatch.setenv("AISTUDIO_API_KEY", " single,key ")
    monkeypatch.setenv("AISTUDIO_API_KEYS", " first, ,second,first,, ")
    keys = Settings().api_keys
    assert isinstance(keys, frozenset)
    assert keys == {"single,key", "first", "second"}


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["yaml", "settings", "AISTUDIO_API_KEY", "AISTUDIO_API_KEYS"])
async def test_dedicated_key_disables_password_fallback(monkeypatch, source):
    monkeypatch.setattr(settings, "web_password", "admin")
    if source == "yaml":
        monkeypatch.setattr(model_defaults, "get_configured_api_keys", lambda: {"inference"})
    elif source == "settings":
        monkeypatch.setattr(settings, "api_keys", frozenset({"inference"}))
    elif source == "AISTUDIO_API_KEY":
        monkeypatch.setenv(source, " inference ")
    else:
        monkeypatch.setenv(source, " other, , inference ,")

    async with _build_client() as client:
        assert (await client.get("/protected?key=inference")).status_code == 200
        assert (await client.get("/protected?key=admin")).status_code == 401


@pytest.mark.asyncio
async def test_password_only_fallback_requires_valid_password(monkeypatch):
    monkeypatch.setattr(settings, "web_password", "admin")
    monkeypatch.setenv("AISTUDIO_API_KEY", "  ")
    monkeypatch.setenv("AISTUDIO_API_KEYS", " , ,")
    async with _build_client() as client:
        assert (await client.get("/protected")).status_code == 401
        assert (await client.get("/protected?key=wrong")).status_code == 401
        assert (await client.get("/protected?key=admin")).status_code == 200
        assert (await client.get("/management?key=admin")).status_code == 200


@pytest.mark.asyncio
async def test_plural_env_only_keeps_web_and_inference_keys_separate(monkeypatch):
    monkeypatch.setattr(settings, "web_password", "admin")
    monkeypatch.setenv("AISTUDIO_API_KEYS", " first, ,second,first ")
    assert Settings().api_keys == {"first", "second"}
    async with _build_client() as client:
        for key in ("first", "second"):
            assert (await client.get("/protected?key=" + key)).status_code == 200
            assert (await client.get("/management?key=" + key)).status_code == 401
        assert (await client.get("/protected?key=admin")).status_code == 401
        assert (await client.get("/management?key=admin")).status_code == 200


@pytest.mark.parametrize("keys", ["shared-secret", "other, shared-secret"])
def test_colliding_key_is_rejected_for_both_roles(monkeypatch, keys):
    monkeypatch.setattr(settings, "web_password", "shared-secret")
    monkeypatch.setenv("AISTUDIO_API_KEYS", keys)
    warn = MagicMock()
    monkeypatch.setattr(dependencies.logger, "warning", warn)
    request = Request({"type": "http", "query_string": b"",
                       "headers": [(b"authorization", b"Bearer shared-secret")]})
    for verify in (require_web_auth, require_api_key):
        warn.reset_mock()
        with pytest.raises(HTTPException) as exc:
            verify(request)
        assert exc.value.status_code == 401
        assert "安全警告" in str(warn.call_args_list)
        assert "shared-secret" not in str(warn.call_args_list)
    assert trusted_caller(request) == (False, "")
    if "other" in keys:
        require_api_key(Request({"type": "http", "query_string": b"key=other", "headers": []}))


@pytest.mark.asyncio
async def test_bearer_token_is_accepted(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", frozenset({"secret-token"}))
    async with _build_client() as client:
        response = await client.get(
            "/protected", headers={"Authorization": "Bearer secret-token"}
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True}


@pytest.mark.asyncio
async def test_x_api_key_is_accepted(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", frozenset({"secret-token"}))
    async with _build_client() as client:
        response = await client.get("/protected", headers={"X-API-Key": "secret-token"})
        assert response.status_code == 200
        assert response.json() == {"ok": True}


@pytest.mark.asyncio
async def test_x_goog_api_key_is_accepted(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", frozenset({"secret-token"}))
    async with _build_client() as client:
        response = await client.get(
            "/protected", headers={"x-goog-api-key": "secret-token"}
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True}


@pytest.mark.asyncio
async def test_query_param_key_is_accepted(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", frozenset({"secret-token"}))
    async with _build_client() as client:
        response = await client.get("/protected?key=secret-token")
        assert response.status_code == 200
        assert response.json() == {"ok": True}


@pytest.mark.asyncio
async def test_missing_or_invalid_api_key_returns_401(monkeypatch):
    monkeypatch.setattr(settings, "api_keys", frozenset({"secret-token"}))
    async with _build_client() as client:
        response = await client.get("/protected")
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


def test_dependencies_timing_safe_auth(monkeypatch):
    """Verify constant-time comparison and empty password guard."""
    monkeypatch.setattr(settings, "web_password", "super_secret_admin_pass")
    monkeypatch.setattr(settings, "api_keys", frozenset({"key123"}))

    # require_web_auth with correct password
    req_good = MagicMock(spec=Request)
    req_good.method = "POST"
    req_good.headers = {"authorization": "Bearer super_secret_admin_pass"}
    req_good.query_params = {}
    require_web_auth(req_good)

    # require_web_auth with wrong password
    req_bad = MagicMock(spec=Request)
    req_bad.method = "POST"
    req_bad.headers = {"authorization": "Bearer wrong"}
    req_bad.query_params = {}
    with pytest.raises(HTTPException) as exc_info:
        require_web_auth(req_bad)
    assert exc_info.value.status_code == 401

    # The same admin credential cannot authorize inference with a dedicated key.
    with pytest.raises(HTTPException) as exc_info:
        require_api_key(req_good)
    assert exc_info.value.status_code == 401
    compare = MagicMock(wraps=secrets.compare_digest)
    monkeypatch.setattr(secrets, "compare_digest", compare)
    req_good.headers = {"x-api-key": "key123"}
    require_api_key(req_good)
    compare.assert_called_once_with(b"key123", b"key123")

    # Empty web_password guard
    monkeypatch.setattr(settings, "web_password", "")
    req_empty_pass = MagicMock(spec=Request)
    req_empty_pass.headers = {"x-api-key": ""}
    req_empty_pass.query_params = {}
    with pytest.raises(HTTPException):
        require_api_key(req_empty_pass)


def test_require_web_auth_rejects_html_accept_spoofing(monkeypatch):
    """验证客户端伪造 Accept: text/html 无法绕过管理控制台密码校验。"""
    monkeypatch.setattr(settings, "web_password", "super_secret_admin_pass")

    req_spoof = MagicMock(spec=Request)
    req_spoof.method = "GET"
    req_spoof.headers = {"accept": "text/html,application/xhtml+xml"}
    req_spoof.query_params = {}
    with pytest.raises(HTTPException) as exc_info:
        require_web_auth(req_spoof)
    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/accounts", "/accounts/"])
async def test_accounts_html_checks_auth_before_returning_404(monkeypatch, path):
    monkeypatch.setattr(settings, "web_password", "test-admin")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=engine_app),
        base_url="http://test",
        headers={"Accept": "text/html"},
    ) as client:
        denied = await client.get(path)
        assert denied.status_code == 401
        assert denied.headers["content-type"] == "application/json"

        authorized = await client.get(path, headers={"Authorization": "Bearer test-admin"})
        assert authorized.status_code == 404
        assert authorized.headers["content-type"] == "application/json"
        assert authorized.json() == {"detail": "Not Found"}
