"""OpenAI 兼容层 thoughtSignature 持久化、流式捕获与缺签名兜底测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aistudio_api.application import openai_compat


@pytest.fixture(autouse=True)
def _isolated_tool_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cache_file = tmp_path / "tool_signatures.json"
    monkeypatch.setenv("AISTUDIO_TOOL_SIGNATURES_FILE", str(cache_file))
    monkeypatch.delenv("AISTUDIO_TOOL_SIGNATURES_PERSIST", raising=False)
    monkeypatch.delenv("AISTUDIO_THOUGHT_SIGNATURE_FALLBACK", raising=False)
    openai_compat.reset_tool_cache(clear_disk=True)
    yield cache_file
    openai_compat.reset_tool_cache(clear_disk=True)


def test_tool_signature_persists_across_simulated_restart(_isolated_tool_cache: Path):
    gemini_payload = {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {
                            "thoughtSignature": "real_sig_from_gemini_123",
                            "functionCall": {
                                "id": "call_context_restart",
                                "name": "context",
                                "args": {"q": "status"},
                            },
                        }
                    ],
                },
                "finishReason": "STOP",
            }
        ]
    }
    resp = openai_compat.gemini_to_openai(gemini_payload, "gemini-4-neon")
    tool_calls = resp["choices"][0]["message"]["tool_calls"]
    assert tool_calls[0]["id"] == "call_context_restart"

    openai_compat.save_tool_cache(force=True)
    assert _isolated_tool_cache.is_file()

    # 模拟进程重启：清空内存缓存后重新加载磁盘文件
    openai_compat.reset_tool_cache(clear_disk=False)
    loaded = openai_compat.load_tool_cache(force=True)
    assert loaded == 1

    _, gemini_req, _ = openai_compat.openai_to_gemini_request(
        {
            "model": "gemini-4-neon",
            "messages": [
                {"role": "user", "content": "check"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_context_restart",
                            "type": "function",
                            "function": {"name": "context", "arguments": '{"q":"status"}'},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_context_restart",
                    "content": '{"ok":true}',
                },
            ],
        }
    )

    model_part = gemini_req["contents"][1]["parts"][0]
    assert model_part["functionCall"] == {"name": "context", "args": {"q": "status"}}
    assert model_part["thoughtSignature"] == "real_sig_from_gemini_123"
    # 客户端省略 tool role 的 name 时也能从持久化缓存恢复
    tool_part = gemini_req["contents"][2]["parts"][0]
    assert tool_part["functionResponse"]["name"] == "context"


def test_missing_signature_uses_validator_skip_fallback_for_uncached_history():
    _, gemini_req, _ = openai_compat.openai_to_gemini_request(
        {
            "model": "gemini-4-neon",
            "messages": [
                {"role": "user", "content": "read context"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "foreign_provider_call_1",
                            "type": "function",
                            "function": {"name": "context", "arguments": '{"q":"a"}'},
                        },
                        {
                            "id": "foreign_provider_call_2",
                            "type": "function",
                            "function": {"name": "context", "arguments": '{"q":"b"}'},
                        },
                    ],
                },
                {"role": "tool", "tool_call_id": "foreign_provider_call_1", "name": "context", "content": "r1"},
                {"role": "tool", "tool_call_id": "foreign_provider_call_2", "name": "context", "content": "r2"},
                {"role": "user", "content": "next"},
                {
                    "role": "assistant",
                    "content": None,
                    "function_call": {"name": "legacy_fn", "arguments": '{"x":1}'},
                },
                {"role": "function", "name": "legacy_fn", "content": '{"ok":1}'},
            ],
        }
    )

    parallel_parts = gemini_req["contents"][1]["parts"]
    assert parallel_parts[0]["thoughtSignature"] == "skip_thought_signature_validator"
    # 并行同轮第 2 个调用无需再注入占位标记
    assert "thoughtSignature" not in parallel_parts[1]

    legacy_part = gemini_req["contents"][3]["parts"][0]
    assert legacy_part["functionCall"] == {"name": "legacy_fn", "args": {"x": 1}}
    assert legacy_part["thoughtSignature"] == "skip_thought_signature_validator"


def test_parallel_cached_first_call_does_not_add_dummy_to_second_call():
    openai_compat._remember_tool("p_1", "context", "real_parallel_first_sig")
    openai_compat._remember_tool("p_2", "context", None)

    _, gemini_req, _ = openai_compat.openai_to_gemini_request(
        {
            "model": "gemini-4-neon",
            "messages": [
                {"role": "user", "content": "go"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "p_1", "type": "function", "function": {"name": "context", "arguments": "{}"}},
                        {"id": "p_2", "type": "function", "function": {"name": "context", "arguments": "{}"}},
                    ],
                },
                {"role": "tool", "tool_call_id": "p_1", "content": "1"},
                {"role": "tool", "tool_call_id": "p_2", "content": "2"},
            ],
        }
    )

    parts = gemini_req["contents"][1]["parts"]
    assert parts[0]["thoughtSignature"] == "real_parallel_first_sig"
    assert "thoughtSignature" not in parts[1]


def test_client_passthrough_and_env_disable_behavior(monkeypatch: pytest.MonkeyPatch):
    openai_compat._remember_tool("call_cached", "context", "cached_sig")

    _, gemini_req, _ = openai_compat.openai_to_gemini_request(
        {
            "model": "gemini-4-neon",
            "messages": [
                {"role": "user", "content": "hi"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_cached",
                            "type": "function",
                            "function": {"name": "context", "arguments": "{}"},
                            "extra_content": {"google": {"thought_signature": "client_override_sig"}},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_cached", "content": "ok"},
            ],
        }
    )
    assert gemini_req["contents"][1]["parts"][0]["thoughtSignature"] == "client_override_sig"

    monkeypatch.setenv("AISTUDIO_THOUGHT_SIGNATURE_FALLBACK", "off")
    _, strict_req, _ = openai_compat.openai_to_gemini_request(
        {
            "model": "gemini-4-neon",
            "messages": [
                {"role": "user", "content": "hi"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "uncached_strict", "type": "function", "function": {"name": "context", "arguments": "{}"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "uncached_strict", "content": "ok"},
            ],
        }
    )
    assert "thoughtSignature" not in strict_req["contents"][1]["parts"][0]


@pytest.mark.asyncio
async def test_openai_stream_captures_leading_and_trailing_standalone_signatures():
    def _sse(parts: list[dict[str, object]], finish: str | None = None) -> str:
        cand: dict[str, object] = {"content": {"role": "model", "parts": parts}}
        if finish:
            cand["finishReason"] = finish
        return "data: " + json.dumps({"candidates": [cand]}, ensure_ascii=False) + "\n\n"

    chunks = [
        _sse([{"text": "thinking", "thought": True, "thoughtSignature": "think_sig_ignore"}]),
        _sse([{"thoughtSignature": "leading_sig_for_call1"}]),
        _sse([{"functionCall": {"id": "stream_call_1", "name": "context", "args": {"k": 1}}}]),
        _sse([{"functionCall": {"id": "stream_call_2", "name": "context", "args": {"k": 2}}}]),
        _sse([{"thoughtSignature": "trailing_sig_for_call2"}], finish="STOP"),
    ]

    emitted = [frame async for frame in openai_compat.openai_stream(chunks, "gemini-4-neon")]
    assert any('"finish_reason": "tool_calls"' in frame for frame in emitted)

    assert openai_compat._recall_tool("stream_call_1")["signature"] == "leading_sig_for_call1"
    assert openai_compat._recall_tool("stream_call_2")["signature"] == "trailing_sig_for_call2"


@pytest.mark.asyncio
async def test_independent_upstream_skips_local_client(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    import httpx
    from fastapi.responses import JSONResponse

    from aistudio_api.api.app import app
    from aistudio_api.api.dependencies import get_client
    from aistudio_api.application import moon_upstream

    local = Mock(side_effect=AssertionError("unexpected local client resolution"))
    monkeypatch.setitem(app.dependency_overrides, get_client, local)
    monkeypatch.setattr(moon_upstream, "match_upstream", lambda model: {"id": "moon"})
    forward = AsyncMock(return_value=JSONResponse({"id": "remote"}))
    monkeypatch.setattr(moon_upstream, "forward_openai_chat", forward)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "moon-gemini-4-neon", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert response.json() == {"id": "remote"}
    forward.assert_awaited_once()
    local.assert_not_called()


@pytest.mark.asyncio
async def test_openai_stream_preflight_returns_real_http_status_on_early_error(
    monkeypatch: pytest.MonkeyPatch,
):
    from unittest.mock import AsyncMock, MagicMock
    import httpx
    from starlette.responses import StreamingResponse
    from aistudio_api.api.app import app
    from aistudio_api.api.dependencies import get_client
    from aistudio_api.api import routes_openai

    monkeypatch.setenv("AISTUDIO_STREAM_PREFLIGHT_SEC", "1.0")

    async def fake_handle_gemini(_model_path, _req, _client, *, stream: bool, is_admin: bool):
        assert stream is True

        async def _sse():
            yield 'data: {"error": {"code": 503, "message": "HTTP 503: high demand", "status": "UNAVAILABLE"}}\n\n'

        return StreamingResponse(_sse(), media_type="text/event-stream")

    monkeypatch.setattr(routes_openai, "handle_gemini_generate_content", fake_handle_gemini)
    monkeypatch.setitem(app.dependency_overrides, get_client, lambda: MagicMock())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as http_client:
            resp = await http_client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-4-neon",
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert resp.status_code == 503
    body = resp.json()
    assert body["error"]["code"] == 503
    assert "high demand" in body["error"]["message"]


@pytest.mark.asyncio
async def test_openai_stream_preflight_timeout_continues_streaming_200(
    monkeypatch: pytest.MonkeyPatch,
):
    import asyncio
    from unittest.mock import MagicMock
    import httpx
    from starlette.responses import StreamingResponse
    from aistudio_api.api.app import app
    from aistudio_api.api.dependencies import get_client
    from aistudio_api.api import routes_openai

    monkeypatch.setenv("AISTUDIO_STREAM_PREFLIGHT_SEC", "0.05")

    async def fake_handle_gemini(_model_path, _req, _client, *, stream: bool, is_admin: bool):
        assert stream is True

        async def _sse():
            await asyncio.sleep(0.12)
            yield 'data: {"candidates":[{"content":{"role":"model","parts":[{"text":"slow ok"}]},"finishReason":"STOP"}]}\n\n'

        return StreamingResponse(_sse(), media_type="text/event-stream")

    monkeypatch.setattr(routes_openai, "handle_gemini_generate_content", fake_handle_gemini)
    monkeypatch.setitem(app.dependency_overrides, get_client, lambda: MagicMock())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as http_client:
            resp = await http_client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-4-neon",
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
    finally:
        app.dependency_overrides.pop(get_client, None)

    assert resp.status_code == 200
    assert "slow ok" in resp.text


def test_terminal_prefill_is_text_only():
    from aistudio_api.application.openai_compat import openai_to_gemini_request

    def last(content, model="models/gemini-4-carbon", **extra):
        _, payload, _ = openai_to_gemini_request({
            "model": model,
            "messages": [{"role": "user", "content": "go"},
                         {"role": "assistant", "content": content, **extra}],
        })
        return payload["contents"][-1]

    assert last("   ") == {"role": "user", "parts": [{"text": "go"}]}
    tail = last(["foo", " ", {"type": "text", "text": "bar"}])
    assert tail["role"] == "user" and tail["parts"][-1]["text"].endswith("foo bar")
    assert last("foo", "gemini-2.5-pro")["role"] == "model"
    assert last("foo", thought_signature="sig")["role"] == "model"
    assert last([{"type": "image_url", "image_url": "data:image/png;base64,AA=="}])["parts"][0]["inlineData"]
    assert last(None, tool_calls=[{"function": {"name": "run", "arguments": "{}"}}])["parts"][0]["functionCall"]
