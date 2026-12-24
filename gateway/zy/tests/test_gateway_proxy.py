"""End-to-end proxy tests for OpenAI /v1 + Gemini /v1beta, bucket quota, RPM, and privacy isolation."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

_GATEWAY_DIR = Path(__file__).resolve().parents[2]
if str(_GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(_GATEWAY_DIR))

from gateway import gateway as gw  # noqa: E402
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
    with TestClient(gw.app) as client:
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

        # 3. Upstream 500 error -> MUST NOT deduct quota on 3.1 Pro Preview
        mock_up.status = 500
        mock_up.body = b'{"error":{"message":"upstream boom"}}'
        r3 = client.post(
            "/v1/chat/completions",
            headers={"x-api-key": kv},
            json={"model": "gemini-3.1-pro-preview", "messages": [{"role": "user", "content": "fail test"}]},
        )
        assert r3.status_code == 500

    snap = store.get_quota_snapshot_for_key(key_row)
    bmap = {b["id"]: b for b in snap["buckets"]}
    assert bmap["pg-gemini-4-carbon"]["used"] == 1 and bmap["pg-gemini-4-carbon"]["remaining"] == zy_db.UNLIMITED
    assert bmap["pg-gemini-4-neon"]["used"] == 1 and bmap["pg-gemini-4-neon"]["remaining"] == zy_db.UNLIMITED
    assert bmap["pg-gemini-3.1-pro-preview"]["used"] == 0 and bmap["pg-gemini-3.1-pro-preview"]["remaining"] == zy_db.UNLIMITED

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

    store = zy_db.reset_store_for_test(tmp_path / "slow.db")
    store.set_settings({"admin_discord_id": "999001"})
    _, key = store.issue_or_get_discord_key(
        discord_id="999001", username="bob", global_name="Bob", guild_id="guild-leinai",
    )
    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw, "GRACE", 0.001)
        upstream = SlowClient(429, b'{"error":{"message":"queue timeout"}}')
        monkeypatch.setattr(gw, "_client", upstream)
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer " + key["key_value"]},
            json={"model": "gemini-4-carbon-high", "messages": [{"role": "user", "content": "slow"}]},
        )
        assert upstream.last_url and response.status_code == 429
