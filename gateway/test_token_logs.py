"""调用日志 Token 展示的单元测试（标准库 unittest）。

刻意做到「三不」：
    不启动 uvicorn（用 TestClient 在进程内跑）；
    不碰真实 cache/*.json（GATEWAY_CACHE_FILE / GATEWAY_QUOTA_FILE 指向临时目录）；
    不读 New API 的 sqlite（_token_index_cached 打桩成空表）。
所以可以放心在网关正跑着的时候执行。
"""

from __future__ import annotations

import asyncio
import atexit
import json
import re
import secrets
import os
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

_TEMP = tempfile.TemporaryDirectory(prefix="egg-gateway-tests-")
_DATA = Path(_TEMP.name)


def _tmp_path(name: str) -> Path:
    return _DATA / name


atexit.register(_TEMP.cleanup)
os.environ["EGG_DATA_DIR"] = str(_DATA)
os.environ["GATEWAY_DB_PATH"] = str(_tmp_path("egg_relay.db"))
os.environ["GATEWAY_PUBLIC_REQUIRE_PORTAL"] = "0"
os.environ["GATEWAY_CACHE_FILE"] = str(_tmp_path("responses.json"))
os.environ["GATEWAY_QUOTA_FILE"] = str(_tmp_path("quotas.json"))
os.environ["GATEWAY_TOKENS_FILE"] = str(_tmp_path("tokens.json"))
os.environ["GATEWAY_SLUG_FILE"] = str(_tmp_path("slug.txt"))
os.environ["GATEWAY_LOG_FILE"] = str(_tmp_path("logs.json"))
os.environ["GATEWAY_NEWAPI_DB"] = str(_tmp_path("one-api.db"))
os.environ["GATEWAY_QUOTA"] = "0"  # 测试不关心配额

from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import cache_store  # noqa: E402
from gateway import gateway  # noqa: E402
import log_store  # noqa: E402

ADMIN_HOST = "http://127.0.0.1:3001"
MODEL = "pg-gemini-4-carbon"


def _lease_login(client, uid=1):
    """Issue the same browser-bound session and CSRF pair as the login endpoint."""
    browser = secrets.token_urlsafe(32)
    request = Request({"type": "http", "headers": []})
    request.state.browser_bind_hash = gateway.admin_auth.token_hash(browser)
    response = gateway.JSONResponse({})
    asyncio.run(gateway._issue_admin_cookie(response, uid=uid, request=request,
                                            secure=client.base_url.scheme == "https", mfa=True))
    host = client.base_url.host
    client.cookies.set("zy_browser_id", browser, domain=host)
    for header in response.headers.getlist("set-cookie"):
        name, value = header.split(";", 1)[0].split("=", 1)
        client.cookies.set(name, value, domain=host)
    client.headers["X-CSRF-Token"] = client.cookies["gw_csrf"]


def _admin_key(case, name):
    db = gateway.zy_db
    case.addCleanup(setattr, db, "_GLOBAL_STORE", db._GLOBAL_STORE)
    store = db.reset_store_for_test(_tmp_path(f"{uuid.uuid4().hex}.db"))
    did = "888001"
    store.set_settings({"admin_discord_id": did})
    _, key = store.issue_or_get_discord_key(discord_id=did, username=name)
    return key["key_value"]


# ------------------------------------------------------------------ 假上游


class _FakeResponse:
    def __init__(self, status_code: int, payload: bytes) -> None:
        self.status_code = status_code
        self.content = payload
        self.headers = {"content-type": "application/json"}


class _FakeStream:
    def __init__(self, chunks: list[bytes], status_code: int) -> None:
        self.status_code = status_code
        self._chunks = chunks

    async def aread(self) -> bytes:
        return b"".join(self._chunks)

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeStreamCtx:
    def __init__(self, chunks: list[bytes], status_code: int) -> None:
        self._stream = _FakeStream(chunks, status_code)

    async def __aenter__(self) -> _FakeStream:
        return self._stream

    async def __aexit__(self, *exc) -> bool:
        return False


class _FakeClient:
    """够用的 httpx.AsyncClient 替身：只实现 request / stream。"""

    def __init__(
        self,
        payload: dict | None = None,
        *,
        delay: float = 0.0,
        chunks: list[bytes] | None = None,
        stream_status: int = 200,
        status: int = 200,
    ) -> None:
        self.payload = payload or {}
        self.delay = delay
        self.chunks = chunks or []
        self.stream_status = stream_status
        self.status = status
        self.request_count = 0
        self.last_body: bytes = b""

    async def request(self, method, url, headers=None, content=None):
        self.request_count += 1
        if content:
            self.last_body = content
        if self.delay:
            await asyncio.sleep(self.delay)
        payload = json.dumps(self.payload, ensure_ascii=False).encode("utf-8")
        return _FakeResponse(self.status, payload)

    def stream(self, method, url, headers=None, content=None):
        if content:
            self.last_body = content
        return _FakeStreamCtx(self.chunks, self.stream_status)


def _completion(text: str, usage: dict | None) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": usage or {},
    }


# ------------------------------------------------------------------ cache_store


class TestNormalizeUsage(unittest.TestCase):
    def test_openai_fields(self):
        self.assertEqual(
            cache_store.normalize_usage(
                {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}
            ),
            {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46},
        )

    def test_input_output_alias(self):
        self.assertEqual(
            cache_store.normalize_usage({"input_tokens": 5, "output_tokens": 6}),
            {"prompt_tokens": 5, "completion_tokens": 6, "total_tokens": 11},
        )

    def test_gemini_counts_thoughts_as_output(self):
        self.assertEqual(
            cache_store.normalize_usage(
                {
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 5,
                    "thoughtsTokenCount": 3,
                    "totalTokenCount": 25,
                }
            ),
            {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 25},
        )

    def test_total_derived_when_missing(self):
        self.assertEqual(
            cache_store.normalize_usage({"prompt_tokens": 3, "completion_tokens": 4}),
            {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        )

    def test_no_valid_number_returns_none(self):
        for raw in (None, {}, "x", {"prompt_tokens": "12"}, {"prompt_tokens": True}, []):
            self.assertIsNone(cache_store.normalize_usage(raw), raw)


class TestExtractReply(unittest.TestCase):
    def test_nonstream_json(self):
        raw = json.dumps(_completion("你好", {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}))
        text, finish, usage = cache_store.extract_reply(raw)
        self.assertEqual(text, "你好")
        self.assertEqual(finish, "stop")
        self.assertEqual(usage, {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3})

    def test_tool_calls_without_content_still_yields_usage(self):
        raw = json.dumps(
            {
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{"id": "call_1", "type": "function"}],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
            }
        )
        text, finish, usage = cache_store.extract_reply(raw)
        self.assertEqual(text, "")
        self.assertEqual(finish, "tool_calls")
        self.assertEqual(usage, {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13})

    def test_stream_tail_usage_chunk_with_empty_choices(self):
        frames = [
            'data: {"choices":[{"index":0,"delta":{"content":"你"}}]}',
            'data: {"choices":[{"index":0,"delta":{"content":"好"}}]}',
            'data: {"choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7,"total_tokens":18}}',
            "data: [DONE]",
        ]
        text, finish, usage = cache_store.extract_reply("\n\n".join(frames))
        self.assertEqual(text, "你好")
        self.assertIsNone(finish)
        self.assertEqual(usage, {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18})

    def test_multiline_sse_scalar_is_part_of_the_event(self):
        raw = 'data: {"choices":[{"delta":{"content":\ndata: "hello"\ndata: }}]}\n\n'
        self.assertEqual(cache_store.extract_reply(raw), ("hello", None, None))

    def test_bare_sse_data_field_adds_an_empty_line(self):
        self.assertFalse(cache_store.is_sse_done("data: [DONE]\ndata\n\n"))
        raw = 'data: {"ok":\ndata\ndata: true}\n\n'
        self.assertEqual(list(cache_store._iter_sse_data(raw)), ['{"ok":\n\ntrue}'])
        self.assertEqual(list(cache_store._iter_sse_json(raw)), [{"ok": True}])

    def test_invalid_combined_sse_event_is_discarded(self):
        raw = 'data: {"choices":[{"delta":{"content":"hello"}}]}\ndata: invalid\n\n'
        self.assertEqual(list(cache_store._iter_sse_json(raw)), [])
        self.assertEqual(cache_store.extract_reply(raw), ("", None, None))
        self.assertEqual(list(cache_store._iter_sse_json(raw + 'data: {"ok":true}\n\n')), [{"ok": True}])

    def test_sse_done_is_classified_after_assembly(self):
        raw = 'data: {"choices":[{"delta":{"content":"hi"}}]}\ndata: [DONE]\n\n'
        payload = '{"choices":[{"delta":{"content":"hi"}}]}\n[DONE]'
        self.assertEqual(list(cache_store._iter_sse_data(raw)), [payload])
        self.assertFalse(cache_store.is_sse_done(raw))
        with patch.object(cache_store.json, "loads", wraps=json.loads) as loads:
            self.assertEqual(list(cache_store._iter_sse_json(raw + "data: [DONE]\n\ndata: \t\n\n")), [])
            loads.assert_called_once_with(payload)
        self.assertEqual(cache_store.extract_reply(raw), ("", None, None))

    def test_sse_done_requires_one_exact_payload(self):
        done = "data: [DONE]\n\n"
        self.assertTrue(cache_store.is_sse_done(done))
        self.assertTrue(cache_store.is_sse_done(b"id: 1\ndata: [DONE]\n\n"))
        self.assertTrue(cache_store.is_sse_done("\ufeffdata:[DONE]\r\n\r\n"))
        self.assertFalse(cache_store.is_sse_done("\ufeff" + done, strip_bom=False))
        for raw in ("", " " + done, "\ufeff\ufeff" + done, ": ping\n\n\ufeff" + done,
                    "data:  [DONE]\n\n", "data:\t[DONE]\n\n", "data: [DONE] \n\n",
                    "data:\n" + done, done + "data:\n\n", done + done, done + "data: {}\n\n"):
            with self.subTest(raw=raw):
                self.assertFalse(cache_store.is_sse_done(raw))

    def test_sse_mixed_line_endings_and_metadata(self):
        raw = 'id: 1\r\ndata: {"choices":\r: comment\ndata:  [{"delta":{"content":"hi"}}]}\r\r\n'
        raw += 'id: 2\ndata: {"choices":[{"delta":{"content":"!"}}]}\n\rdata: [DONE]\n\n'
        self.assertEqual(list(cache_store._iter_sse_data(raw)), [
            '{"choices":\n [{"delta":{"content":"hi"}}]}', '{"choices":[{"delta":{"content":"!"}}]}', "[DONE]",
        ])
        self.assertEqual(cache_store.extract_reply(raw), ("hi!", None, None))

    def test_sse_non_object_json_has_no_reply_fields(self):
        raw = 'data: null\n\ndata: [1, 2]\n\ndata: "text"\n\n'
        self.assertEqual(list(cache_store._iter_sse_json(raw)), [None, [1, 2], "text"])
        self.assertEqual(cache_store.extract_reply(raw), ("", None, None))
        self.assertFalse(cache_store.has_tool_calls(raw))
        self.assertIsNone(cache_store.extract_error(raw))

    def test_sse_bom_only_at_stream_start(self):
        frame = '\ufeffdata: {"choices":[{"delta":{"content":"hello","tool_calls":[{}]}}]}\n\n'
        self.assertEqual(cache_store.extract_reply(frame), ("hello", None, None))
        self.assertTrue(cache_store.has_tool_calls(frame))
        for raw in (": ping\n\n" + frame, "\ufeff" + frame):
            self.assertEqual(cache_store.extract_reply(raw), ("", None, None))
        self.assertEqual(list(cache_store._iter_sse_json(frame, strip_bom=False)), [])
        self.assertEqual(cache_store.extract_reply(frame, strip_bom=False), ("", None, None))
        self.assertFalse(cache_store.has_tool_calls(frame, strip_bom=False))
        error = '\ufeffdata: {"error":"boom"}\n\n'
        self.assertEqual(cache_store.extract_error(error), (502, "upstream_error", "boom"))
        self.assertIsNone(cache_store.extract_error(error, strip_bom=False))

    def test_sse_ignores_indented_data_fields(self):
        for prefix in ("", "event: metadata\n"):
            with self.subTest(prefix=prefix):
                raw = prefix + ' data: {"choices":[{"delta":{"content":"X","tool_calls":[{}]}}]}\n\n'
                self.assertEqual(cache_store.extract_reply(raw), ("", None, None))
                self.assertFalse(cache_store.has_tool_calls(raw))
                self.assertIsNone(cache_store.extract_error(prefix + ' data: {"error":"boom"}\n\n'))

    def test_multiline_sse_across_event_boundaries(self):
        for eol in ("\r", "\n", "\r\n"):
            with self.subTest(eol=eol):
                raw = eol.join([
                    'data: {"choices":', 'data: [{"delta":{"content":"a"}}]}', "",
                    'data: {"choices":[{"delta":{"content":"b"},"finish_reason":"stop"}]}', "", "",
                ])
                self.assertEqual(cache_store.extract_reply(raw), ("ab", "stop", None))

    def test_sse_preserves_unicode_separators_in_content(self):
        raw = 'data: {"choices":[{"delta":{"content":"a\u2028b\u2029c"}}]}\n\n'.encode("utf-8")
        self.assertEqual(cache_store.extract_reply(raw), ("a\u2028b\u2029c", None, None))

    def test_extract_text_stays_compatible(self):
        raw = json.dumps(_completion("兼容", {"prompt_tokens": 1, "completion_tokens": 1}))
        self.assertEqual(cache_store.extract_text(raw), ("兼容", "stop"))


# ------------------------------------------------------------------ log_store


# ------------------------------------------------------------------ 留存与持久化


def _log_item(ts: float, model: str, status: int = 200, tokens: int = 0) -> dict:
    return {
        "ts": ts, "key_id": "kid-1", "key_name": "A", "model": model,
        "status": status, "duration_ms": 1.0, "is_cache": False, "is_stream": False,
        "error_type": "", "error_message": "", "quota_used": None, "quota_limit": None,
        "prompt_tokens": tokens, "completion_tokens": 0, "total_tokens": tokens,
    }


def _stamp_last_log(ts: float) -> None:
    with log_store._database() as conn:
        row = conn.execute("SELECT id, payload FROM access_logs ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            payload = json.loads(row[1])
            payload["ts"] = ts
            conn.execute("UPDATE access_logs SET ts=?, payload=? WHERE id=?", (ts, json.dumps(payload), row[0]))


class TestLogRetention(unittest.TestCase):
    def setUp(self):
        log_store.clear()

    def tearDown(self):
        log_store.clear()

    def test_retention_cutoff_uses_16_boundary(self):
        before = datetime(2026, 5, 10, 10, 0, 0).timestamp()
        after = datetime(2026, 5, 10, 20, 0, 0).timestamp()
        self.assertAlmostEqual(
            log_store.retention_cutoff_ts(before),
            datetime(2026, 5, 3, 16, 0, 0).timestamp(),
        )
        self.assertAlmostEqual(
            log_store.retention_cutoff_ts(after),
            datetime(2026, 5, 4, 16, 0, 0).timestamp(),
        )

    def test_keeps_seven_cycles_and_drops_older(self):
        cutoff = log_store.retention_cutoff_ts()
        log_store.append(_log_item(cutoff - 1, "drop"))
        log_store.append(_log_item(cutoff + 1, "keep"))
        self.assertEqual([r["model"] for r in log_store.query()], ["keep"])
        self.assertEqual(log_store.stats()["total"], 1)

    def test_record_prunes_expired_on_write(self):
        cutoff = log_store.retention_cutoff_ts()
        log_store.append(_log_item(cutoff - 10, "stale"))
        log_store.record(key_id="kid-1", key_name="A", model="fresh",
                         status=200, duration_ms=1.0)
        self.assertEqual([r["model"] for r in log_store.query()], ["fresh"])

    def test_save_and_load_roundtrip(self):
        log_store.record(
            key_id="kid-a", key_name="A", model="m1", status=200, duration_ms=1.0,
            usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        )
        self.assertEqual(log_store.load(), 1)
        row = log_store.query()[0]
        self.assertEqual(row["model"], "m1")
        self.assertEqual(row["total_tokens"], 3)

    def test_load_drops_expired_entries(self):
        cutoff = log_store.retention_cutoff_ts()
        log_store.append(_log_item(cutoff + 5, "keep"))
        log_store.append(_log_item(cutoff - 5, "drop"))
        self.assertEqual(log_store.load(), 1)
        self.assertEqual(log_store.query()[0]["model"], "keep")


class TestLogStore(unittest.TestCase):
    def setUp(self):
        log_store.clear()

    def _record(self, usage=None, **kw):
        params = dict(
            key_id="kid-1",
            key_name="朋友A",
            model=MODEL,
            status=200,
            duration_ms=12.3,
            usage=usage,
        )
        params.update(kw)
        log_store.record(**params)

    def test_usage_fields_are_normalized_ints(self):
        self._record({"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46})
        row = log_store.query()[0]
        self.assertEqual(row["prompt_tokens"], 12)
        self.assertEqual(row["completion_tokens"], 34)
        self.assertEqual(row["total_tokens"], 46)

    def test_missing_usage_keeps_none(self):
        self._record(None)
        row = log_store.query()[0]
        self.assertIsNone(row["prompt_tokens"])
        self.assertIsNone(row["completion_tokens"])
        self.assertIsNone(row["total_tokens"])

    def test_stats_sums_and_ignores_none(self):
        self._record({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        self._record({"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27})
        self._record(None)
        stats = log_store.stats()
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["prompt_tokens"], 30)
        self.assertEqual(stats["completion_tokens"], 12)
        self.assertEqual(stats["total_tokens"], 42)

    def test_stats_filtered_by_key(self):
        self._record({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        self._record({"prompt_tokens": 99, "completion_tokens": 1, "total_tokens": 100}, key_id="kid-2")
        stats = log_store.stats("kid-2")
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["total_tokens"], 100)

    def _stamp(self, ts: float) -> None:
        """把刚写入的那条日志的时间改掉，构造确定的周期边界。"""
        _stamp_last_log(ts)

    def test_range_filter_applies_to_query_stats_and_models(self):
        now = time.time()
        old, mid, new = now - 300, now - 200, now - 100
        self._record({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, model="m-old")
        self._stamp(old)
        self._record({"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4}, model="m-mid")
        self._stamp(mid)
        self._record({"prompt_tokens": 3, "completion_tokens": 3, "total_tokens": 6}, model="m-new")
        self._stamp(new)

        # 左闭右开：mid 在区间内，new 不在
        rows = log_store.query(start_ts=mid, end_ts=new)
        self.assertEqual([r["model"] for r in rows], ["m-mid"])
        self.assertEqual(len(log_store.query()), 3, "不传区间应保持原有行为")

        stats = log_store.stats(start_ts=mid, end_ts=new)
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["total_tokens"], 4)
        self.assertEqual(log_store.models_of(start_ts=old, end_ts=mid), ["m-old"])
        self.assertEqual(log_store.models_of(), ["m-mid", "m-new", "m-old"])


# ------------------------------------------------------------------ gateway 工具


class TestEnsureStreamUsage(unittest.TestCase):
    def test_injects_when_absent(self):
        body = json.dumps({"model": MODEL, "stream": True}).encode("utf-8")
        obj = json.loads(gateway._ensure_stream_usage(body))
        self.assertEqual(obj["stream_options"], {"include_usage": True})
        self.assertTrue(obj["stream"])

    def test_keeps_other_stream_options(self):
        body = json.dumps(
            {"model": MODEL, "stream": True, "stream_options": {"foo": 1}}
        ).encode("utf-8")
        obj = json.loads(gateway._ensure_stream_usage(body))
        self.assertEqual(obj["stream_options"], {"foo": 1, "include_usage": True})

    def test_respects_explicit_false(self):
        raw = json.dumps(
            {"model": MODEL, "stream": True, "stream_options": {"include_usage": False}}
        ).encode("utf-8")
        self.assertEqual(gateway._ensure_stream_usage(raw), raw)

    def test_non_json_body_untouched(self):
        self.assertEqual(gateway._ensure_stream_usage(b"not-json"), b"not-json")


class TestOptTs(unittest.TestCase):
    def test_invalid_becomes_none(self):
        self.assertIsNone(gateway._opt_ts(None))
        self.assertIsNone(gateway._opt_ts("  "))
        self.assertIsNone(gateway._opt_ts("abc"))

    def test_float_passthrough(self):
        self.assertEqual(gateway._opt_ts("12.5"), 12.5)
        self.assertEqual(gateway._opt_ts(" 1700000000 "), 1700000000.0)


# ------------------------------------------------------------------ 错误解析


class TestExtractError(unittest.TestCase):
    def test_json_error(self):
        raw = json.dumps(
            {"error": {"message": "boom", "type": "overloaded_error", "code": 503}}
        )
        self.assertEqual(cache_store.extract_error(raw), (503, "overloaded_error", "boom"))

    def test_sse_error_frame(self):
        raw = (
            'data: {"choices":[{"index":0,"delta":{"content":"x"}}]}\n\n'
            'data: {"error":{"message":"quota exceeded","code":429}}\n\n'
            "data: [DONE]\n\n"
        )
        self.assertEqual(cache_store.extract_error(raw), (429, "upstream_error", "quota exceeded"))

    def test_defaults_to_502_and_upstream_error(self):
        self.assertEqual(
            cache_store.extract_error('{"error":{"message":"x"}}'),
            (502, "upstream_error", "x"),
        )
        # code 不是有效错误码时也落 502
        self.assertEqual(
            cache_store.extract_error('{"error":{"message":"y","code":200}}')[0], 502
        )

    def test_no_error_returns_none(self):
        self.assertIsNone(cache_store.extract_error(""))
        self.assertIsNone(cache_store.extract_error('{"choices":[]}'))
        self.assertIsNone(cache_store.extract_error('data: {"choices":[]}\n\n'))

    def test_sse_tool_call_with_unicode_separator(self):
        raw = 'data: {"choices":[{"delta":{"tool_calls":[{"function":{"arguments":"a\u2028b"}}]}}]}\n\n'
        self.assertTrue(cache_store.has_tool_calls(raw.encode("utf-8")))

    def test_has_tool_calls(self):
        sse = 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1"}]}}]}\n\n'
        self.assertTrue(cache_store.has_tool_calls(sse))
        self.assertTrue(
            cache_store.has_tool_calls(
                '{"choices":[{"message":{"content":null,"function_call":{"name":"f"}}}]}'
            )
        )
        self.assertFalse(
            cache_store.has_tool_calls('data: {"choices":[{"delta":{"content":"x"}}]}\n\n')
        )
        self.assertFalse(cache_store.has_tool_calls(""))


class TestParseUpstreamError(unittest.TestCase):
    def test_real_http_status_wins(self):
        raw = b'{"error":{"message":"rate limit","code":503}}'
        code, err_type, msg = gateway._parse_upstream_error(raw, 429)
        self.assertEqual(code, 429)
        self.assertEqual(err_type, "rate_limit_error")
        self.assertIn("触发上游限流", msg)
        self.assertIn("原始信息：rate limit", msg)

    def test_body_code_used_when_status_is_200(self):
        raw = b'{"error":{"message":"quota exhausted","code":503}}'
        self.assertEqual(gateway._parse_upstream_error(raw, 200)[0], 503)

    def test_keeps_upstream_type_outside_429_401_403(self):
        raw = b'{"error":{"message":"overloaded","type":"overloaded_error"}}'
        code, err_type, _ = gateway._parse_upstream_error(raw, 500)
        self.assertEqual((code, err_type), (500, "overloaded_error"))

    def test_plain_text_body_falls_back(self):
        code, err_type, msg = gateway._parse_upstream_error(b"bad gateway", 502)
        self.assertEqual((code, err_type), (502, "upstream_error"))
        self.assertIn("bad gateway", msg)

    def test_localize_is_idempotent(self):
        raw = b'{"error":{"message":"rate limit exceeded"}}'
        once = gateway._localize_error(raw, 429)
        twice = gateway._localize_error(once, 429)
        self.assertEqual(
            json.loads(once)["error"]["message"],
            json.loads(twice)["error"]["message"],
        )

    def test_error_fields_keep_reason_when_body_already_localized(self):
        raw = b'{"error":{"message":"rate limit exceeded"}}'
        localized = gateway._localize_error(raw, 429)
        _, msg = gateway._error_fields(429, localized)
        self.assertIn("触发上游限流", msg)
        self.assertIn("rate limit exceeded", msg)


# ------------------------------------------------------------------ 接口与入账


class TestGatewayApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(gateway.app, base_url=ADMIN_HOST)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def setUp(self):
        log_store.clear()
        self._orig_client = gateway._client
        self._orig_grace = gateway.GRACE
        self._orig_index = gateway._token_index_cached
        gateway._token_index_cached = lambda: {}  # 不读 New API 的 sqlite
        self.key = _admin_key(self, "test-friend")
        self.consumed: list[str] = []
        store = gateway.zy_db.get_store()
        self._orig_finish = store.peer.finish_request
        orig_finish = self._orig_finish

        async def record_finish(res, commit, *args, **kwargs):
            if commit and not kwargs.get("record_error", False) and res is not None:
                self.consumed.append(res.model)
            return await orig_finish(res, commit, *args, **kwargs)

        store.peer.finish_request = record_finish
        _lease_login(self.client)

    def tearDown(self):
        gateway._client = self._orig_client
        gateway.GRACE = self._orig_grace
        gateway._token_index_cached = self._orig_index
        store = gateway.zy_db.get_store()
        store.peer.finish_request = self._orig_finish


    def _post_chat(self, stream: bool, **extra):
        payload = {"model": MODEL, "stream": stream, "messages": [{"role": "user", "content": "hi"}]}
        payload.update(extra)
        return self.client.post(
            "/v1/chat/completions", json=payload, headers={"Authorization": f"Bearer {self.key}"}
        )

    def test_logs_page_has_token_columns(self):
        r = self.client.get("/logs")
        self.assertEqual(r.status_code, 404)

    def test_logs_api_exposes_token_fields(self):
        log_store.record(
            key_id="kid-1", key_name="朋友A", model=MODEL, status=200, duration_ms=5.0,
            usage={"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
        )
        body = self.client.get("/__gateway/logs?limit=10").json()
        self.assertTrue(body["success"])
        self.assertEqual(body["stats"]["total_tokens"], 7)
        row = body["logs"][0]
        self.assertEqual(row["prompt_tokens"], 3)
        self.assertEqual(row["completion_tokens"], 4)
        self.assertEqual(row["total_tokens"], 7)

    def test_logs_api_respects_period_params(self):
        now = time.time()
        mid = now - 200
        for ts, model, tokens in ((now - 300, "m-old", 10), (mid, "m-mid", 20)):
            log_store.record(
                key_id="kid-1", key_name="朋友A", model=model, status=200, duration_ms=1.0,
                usage={"prompt_tokens": tokens, "completion_tokens": 1, "total_tokens": tokens + 1},
            )
            _stamp_last_log(ts)

        body = self.client.get(
            f"/__gateway/logs?start_ts={mid - 50}&end_ts={mid + 50}"
        ).json()
        self.assertEqual([r["model"] for r in body["logs"]], ["m-mid"])
        self.assertEqual(body["stats"]["total"], 1)
        self.assertEqual(body["stats"]["prompt_tokens"], 20)
        self.assertEqual(body["models"], ["m-mid"])

        # 非法值按未传处理，退化为「不限时间」
        loose = self.client.get("/__gateway/logs?start_ts=abc&end_ts=").json()
        self.assertEqual(len(loose["logs"]), 2)

    def test_logs_api_stats_follow_all_filters(self):
        now = time.time()
        rows = [
            ("kid-1", "m1", 200, 10),
            ("kid-1", "m2", 500, 20),
            ("kid-2", "m1", 200, 30),
        ]
        for i, (kid, model, status, tokens) in enumerate(rows):
            log_store.record(
                key_id=kid, key_name="A", model=model, status=status,
                duration_ms=1.0,
                usage={"prompt_tokens": tokens, "completion_tokens": 0,
                       "total_tokens": tokens},
            )
            _stamp_last_log(now - 100 + i)

        body = self.client.get("/__gateway/logs?model=m1").json()
        self.assertEqual(body["stats"]["total"], 2)
        self.assertEqual(body["stats"]["ok"], 2)
        self.assertEqual(body["stats"]["total_tokens"], 40)
        self.assertEqual(len(body["logs"]), 2)

        body = self.client.get("/__gateway/logs?only_error=1").json()
        self.assertEqual(body["stats"]["total"], 1)
        self.assertEqual(body["stats"]["error"], 1)
        self.assertEqual(body["stats"]["total_tokens"], 20)

        body = self.client.get("/__gateway/logs?model=m1&key_id=kid-2").json()
        self.assertEqual(body["stats"]["total"], 1)
        self.assertEqual(body["stats"]["total_tokens"], 30)

    def test_deleted_key_name_is_restored_in_logs(self):
        import hashlib
        import sqlite3

        db = _tmp_path("one-api-deleted.db")
        conn = sqlite3.connect(db)
        try:
            conn.execute("create table tokens (name text, key text, deleted_at text)")
            conn.execute(
                "insert into tokens (name, key, deleted_at) values (?,?,?)",
                ("deleted-friend", "deletedkey123", "2026-01-01 00:00:00"),
            )
            conn.commit()
        finally:
            conn.close()

        kid = hashlib.sha256(b"sk-deletedkey123").hexdigest()[:16]
        old = os.environ.get("GATEWAY_NEWAPI_DB")
        os.environ["GATEWAY_NEWAPI_DB"] = str(db)
        try:
            log_store.record(key_id=kid, key_name="sk-****d123", model=MODEL,
                             status=200, duration_ms=1.0)
            body = self.client.get("/__gateway/logs?limit=10").json()
            self.assertEqual(body["logs"][0]["key_name"], "deleted-friend")

            # 配额页仍然不显示已删除密钥
            keys = self.client.get("/__gateway/quota/keys").json()["keys"]
            self.assertNotIn(kid, [k["key_id"] for k in keys])
        finally:
            if old is None:
                os.environ.pop("GATEWAY_NEWAPI_DB", None)
            else:
                os.environ["GATEWAY_NEWAPI_DB"] = old

    def test_logs_page_has_cycle_controls(self):
        r = self.client.get("/logs")
        self.assertEqual(r.status_code, 404)

    def test_nonstream_request_records_usage(self):
        gateway._client = _FakeClient(
            _completion("快速回复", {"prompt_tokens": 21, "completion_tokens": 8, "total_tokens": 29})
        )
        r = self._post_chat(stream=False)
        self.assertEqual(r.status_code, 200)
        rows = log_store.query()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["status"], 200)
        self.assertFalse(row["is_stream"])
        self.assertEqual(row["total_tokens"], 29)
        self.assertEqual(row["completion_tokens"], 8)

    def test_slow_nonstream_request_is_logged(self):
        gateway.GRACE = 0.005
        gateway._client = _FakeClient(
            _completion("慢回复", {"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 42}),
            delay=0.08,
        )
        r = self._post_chat(stream=False)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.text.lstrip().startswith("{"))
        rows = log_store.query()
        self.assertEqual(len(rows), 1, "换行保活路径必须补上日志")
        row = rows[0]
        self.assertEqual(row["status"], 200)
        self.assertFalse(row["is_stream"])
        self.assertEqual(row["prompt_tokens"], 40)
        self.assertEqual(row["total_tokens"], 42)

    def test_stream_request_records_tail_usage(self):
        chunks = [
            b'data: {"choices":[{"index":0,"delta":{"content":"\\u4f60"}}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{"content":"\\u597d"}}]}\n\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7,"total_tokens":18}}\n\n',
            b"data: [DONE]\n\n",
        ]
        fake = _FakeClient(chunks=chunks)
        gateway._client = fake
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("data:", r.text)
        self.assertEqual(r.text.count("data: [DONE]"), 1, "押后发送的 [DONE] 不能丢也不能重复")
        # 透传给上游的请求体应已补上 include_usage
        sent = json.loads(fake.last_body)
        self.assertEqual(sent["stream_options"], {"include_usage": True})
        rows = log_store.query()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["is_stream"])
        self.assertEqual(row["status"], 200)
        self.assertEqual(row["prompt_tokens"], 11)
        self.assertEqual(row["completion_tokens"], 7)
        self.assertEqual(row["total_tokens"], 18)

    def test_stream_upstream_error_is_logged_not_raised(self):
        gateway._client = _FakeClient(chunks=[b'{"error":{"message":"boom"}}'], stream_status=500)
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.json()["error"]["code"], 500)
        rows = log_store.query()
        self.assertEqual(len(rows), 1, "上游报错也必须留一条日志")
        self.assertEqual(rows[0]["status"], 500)  # 真实上游状态码，不再硬编码 502
        self.assertEqual(rows[0]["error_type"], "api_error")
        self.assertIn("boom", rows[0]["error_message"])
        self.assertEqual(self.consumed, [])

    def test_stream_http_503_keeps_real_code_and_type(self):
        gateway._client = _FakeClient(
            chunks=[b'{"error":{"message":"upstream overloaded","type":"overloaded_error","code":503}}'],
            stream_status=503,
        )
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["error"]["code"], 503)
        self.assertIn("overloaded_error", r.text)
        self.assertIn("上游服务过载", r.text)  # 中文化说明已同步给下游
        row = log_store.query()[0]
        self.assertEqual(row["status"], 503)
        self.assertEqual(row["error_type"], "overloaded_error")
        self.assertIn("上游服务过载", row["error_message"])
        self.assertEqual(self.consumed, [])

    def test_stream_http_429_keeps_real_code(self):
        gateway._client = _FakeClient(
            chunks=[b'{"error":{"message":"rate limit exceeded"}}'],
            stream_status=429,
        )
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["error"]["code"], 429)
        row = log_store.query()[0]
        self.assertEqual(row["status"], 429)
        self.assertEqual(row["error_type"], "rate_limit_error")
        self.assertEqual(self.consumed, [])

    def test_stream_inline_error_logs_real_code_without_quota(self):
        chunks = [
            b'data: {"choices":[{"index":0,"delta":{"content":"hi"}}]}\n\n',
            b'data: {"error":{"message":"quota exhausted","code":503,"type":"upstream_error"}}\n\n',
            b'data: [DONE]\n\n',
        ]
        gateway._client = _FakeClient(chunks=chunks)
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn('"code":503', r.text)  # 原报错帧照常透传（上游紧凑格式）
        row = log_store.query()[0]
        self.assertEqual(row["status"], 503)
        self.assertEqual(row["error_type"], "upstream_error")
        self.assertIn("quota exhausted", row["error_message"])
        self.assertEqual(self.consumed, [], "上游报错不能扣朋友配额")

    def test_stream_empty_response_marks_502_and_notifies(self):
        chunks = [
            b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":0,"total_tokens":5}}\n\n',
            b"data: [DONE]\n\n",
        ]
        gateway._client = _FakeClient(chunks=chunks)
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("empty_response", r.text)
        self.assertIn('"code": 502', r.text)
        self.assertIn("空回复", r.text)
        # 错误帧必须排在上游 [DONE] 之前，否则客户端会直接忽略
        self.assertLess(r.text.index("empty_response"), r.text.index("data: [DONE]"))
        row = log_store.query()[0]
        self.assertEqual(row["status"], 502)
        self.assertEqual(row["error_type"], "empty_response")
        self.assertIn("空回复", row["error_message"])
        self.assertEqual(self.consumed, [])

    def test_stream_tool_calls_only_counts_as_success(self):
        chunks = [
            b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1"}]}}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n',
            b"data: [DONE]\n\n",
        ]
        gateway._client = _FakeClient(chunks=chunks)
        r = self._post_chat(stream=True)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("empty_response", r.text)
        row = log_store.query()[0]
        self.assertEqual(row["status"], 200)
        self.assertEqual(self.consumed, [MODEL], "纯工具调用是正常成功，要计次")

    def test_nonstream_error_logs_real_status_and_reason(self):
        gateway._client = _FakeClient({"error": {"message": "invalid model"}}, status=400)
        r = self._post_chat(stream=False)
        self.assertEqual(r.status_code, 400)
        self.assertIn("（原始信息：invalid model）", r.text)
        row = log_store.query()[0]
        self.assertEqual(row["status"], 400)
        self.assertIn("（原始信息：invalid model）", row["error_message"])
        self.assertEqual(self.consumed, [])

    def test_slow_nonstream_error_is_localized(self):
        gateway.GRACE = 0.005
        gateway._client = _FakeClient(
            {"error": {"message": "rate limit exceeded"}}, delay=0.06, status=429
        )
        r = self._post_chat(stream=False)
        self.assertIn("触发上游限流", r.text)
        self.assertIn('"code": 429', r.text)
        row = log_store.query()[0]
        self.assertEqual(row["status"], 429)
        self.assertEqual(row["error_type"], "rate_limit_error")
        self.assertIn("rate limit exceeded", row["error_message"])
        self.assertEqual(self.consumed, [])

    def test_cache_replay_logs_no_new_tokens(self):
        cache_store.save(
            self.key, MODEL, "缓存正文",
            finish_reason="stop",
            usage={"prompt_tokens": 50, "completion_tokens": 60, "total_tokens": 110},
        )
        gateway._client = _FakeClient(_completion("不该被调用", None))
        r = self._post_chat(stream=False, model=MODEL + "-缓存")
        self.assertEqual(r.status_code, 200)
        rows = log_store.query()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["is_cache"])
        self.assertIsNone(rows[0]["prompt_tokens"])
        self.assertIsNone(rows[0]["total_tokens"])


# ------------------------------------------------------------------ 临时域名（方案 B）


class TestQuickTunnel(unittest.TestCase):
    def setUp(self):
        # 三个域名共用同一应用，避免重复启动时争用 gateway.lock。
        self.admin = TestClient(gateway.app, base_url=ADMIN_HOST)
        self.quick = TestClient(gateway.app, base_url="http://new-abc.trycloudflare.com")
        self.old = TestClient(gateway.app, base_url="http://old-xyz.trycloudflare.com")
        for client in (self.admin, self.quick, self.old):
            self.addCleanup(client.close)
        self._orig_url_file = gateway.QUICK_URL_FILE
        self._orig_client = gateway._client
        self._orig_index = gateway._token_index_cached
        gateway._token_index_cached = lambda: {}
        gateway.QUICK_URL_FILE = _tmp_path("current-url.txt")
        gateway.QUICK_URL_FILE.write_text(
            "https://new-abc.trycloudflare.com/\n", encoding="utf-8"
        )
        gateway._client = _FakeClient({"data": [{"id": MODEL}]})
        _lease_login(self.admin)

    def tearDown(self):
        gateway.QUICK_URL_FILE = self._orig_url_file
        gateway._client = self._orig_client
        gateway._token_index_cached = self._orig_index


    def test_read_quick_url_normalizes_and_limits(self):
        self.assertEqual(gateway._read_quick_url(), "https://new-abc.trycloudflare.com")
        self.assertEqual(gateway._quick_host(), "new-abc.trycloudflare.com")
        # 不是 *.trycloudflare.com 一律当没配置
        gateway.QUICK_URL_FILE.write_text("https://evil.example.com/", encoding="utf-8")
        self.assertEqual(gateway._read_quick_url(), "")
        self.assertEqual(gateway._quick_host(), "")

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
        gateway.QUICK_URL_FILE.write_text("", encoding="utf-8")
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
        self.assertFalse(hasattr(gateway, "INJECT_JS"))
        self.assertFalse(hasattr(gateway, "reply_tool"))

    def test_admin_requires_login_and_serves_html(self):
        client = TestClient(gateway.app, base_url=ADMIN_HOST)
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


class TestDeletedKeysFiltered(unittest.TestCase):
    """已被删除（软删除或硬删除）的密钥不应出现在 /__gateway/quota/keys。"""

    def test_filters_soft_and_hard_deleted_keys_when_db_present(self):
        import sqlite3

        db_path = Path(f"_gwtmp_{uuid.uuid4().hex[:8]}_oneapi.db")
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

            gateway.quota_store.consume("sk-alive123456", "gemini-4-argon")
            gateway.quota_store.consume("sk-softdead999", "gemini-4-argon")
            gateway.quota_store.consume("sk-harddead000", "gemini-4-argon")

            os.environ["GATEWAY_NEWAPI_DB"] = str(db_path)
            client = TestClient(gateway.app, base_url=ADMIN_HOST)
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
        client = TestClient(gateway.app)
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

        db_path = Path(f"_gwtmp_{uuid.uuid4().hex[:8]}_users.db")
        try:
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                "create table users (id integer primary key, username text, role integer, quota integer)"
            )
            conn.execute("insert into users values (1, 'root', 100, 1000)")
            conn.execute("insert into users values (2, 'normal', 1, 1000)")
            conn.commit()
            conn.close()

            changed = gateway._ensure_admin_unlimited_quota(str(db_path))
            self.assertEqual(changed, 1)

            conn = sqlite3.connect(str(db_path))
            rows = dict(conn.execute("select username, quota from users").fetchall())
            conn.close()
            self.assertEqual(rows["root"], gateway._ADMIN_QUOTA_TARGET)
            self.assertEqual(rows["normal"], 1000)
        finally:
            if db_path.exists():
                db_path.unlink()

    def test_signed_cookie_survives_store_reopen_and_parses_uid(self):
        db = gateway.zy_db
        self.addCleanup(setattr, db, "_GLOBAL_STORE", db._GLOBAL_STORE)
        path = _tmp_path(f"{uuid.uuid4().hex}.db")
        db.reset_store_for_test(path)
        client = TestClient(gateway.app, base_url=ADMIN_HOST)
        _lease_login(client, uid=7)
        db.reset_store_for_test(path)
        headers = client.build_request("GET", "/admin").headers.raw
        request = Request({"type": "http", "headers": [(k.lower(), v) for k, v in headers]})
        auth = gateway.admin_auth
        request.state.browser_bind_hash = auth.token_hash(request.cookies["zy_browser_id"])
        claims = auth.read_token(gateway._admin_secret(), request.cookies["gw_admin"], "session")
        self.assertEqual(gateway._parse_admin_cookie(request), (False, None))
        asyncio.run(auth.check_session(request, claims))
        self.assertEqual(gateway._parse_admin_cookie(request), (True, 7))

    def test_cache_list_single_char_name_and_delete_by_key_id(self):
        import sqlite3

        db_path = Path(f"_gwtmp_{uuid.uuid4().hex[:8]}_cache.db")
        orig_db = os.environ.get("GATEWAY_NEWAPI_DB")
        gateway.cache_store.clear()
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
            gateway.cache_store.save("sk-singlechar123", "gemini-3.8-flash", "cached-body")

            client = TestClient(gateway.app, base_url=ADMIN_HOST)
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
            self.assertEqual(gateway.cache_store.stats()["entries"], 0)
        finally:
            gateway.cache_store.clear()
            if orig_db is None:
                os.environ.pop("GATEWAY_NEWAPI_DB", None)
            else:
                os.environ["GATEWAY_NEWAPI_DB"] = orig_db
            if db_path.exists():
                db_path.unlink()

    def test_admin_api_contracts_match_ui(self):
        client = TestClient(gateway.app, base_url=ADMIN_HOST)
        _lease_login(client)
        h = client.get("/__gateway/health").json()
        self.assertIn("requests", h["stats"])
        l = client.get("/__gateway/logs?limit=5").json()
        self.assertIn("keys", l)
        self.assertIn("error", l["stats"])

    def test_standalone_token_crud_and_login(self):
        gateway.token_store.clear()
        client = TestClient(gateway.app, base_url=ADMIN_HOST)
        # 错误密码 401
        bad = client.post(
            "/__gateway/login",
            json={"password": "wrong-password"},
        )
        self.assertEqual(bad.status_code, 401)
        # 正确密码 200 并写 cookie
        ok = client.post(
            "/__gateway/login",
            json={"password": gateway._admin_password()},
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
        self.assertIsNotNone(gateway.token_store.verify(full_key))

        # 禁用后校验失败
        t_resp = client.post(
            f"/api/token/{tok['id']}/toggle",
            headers=csrf_hdr,
        )
        self.assertEqual(t_resp.status_code, 200)
        self.assertEqual(t_resp.json()["data"]["status"], 2)
        self.assertIsNone(gateway.token_store.verify(full_key))

        # 删除
        d_resp = client.delete(
            f"/api/token/{tok['id']}",
            headers=csrf_hdr,
        )
        self.assertEqual(d_resp.status_code, 200)
        self.assertEqual(len(gateway.token_store.list_all()), 0)

    def test_my_quota_public_route_and_legacy_host_boundary(self):
        from unittest import mock

        legacy = gateway.token_store.create("quota-friend")
        self.addCleanup(gateway.token_store.delete, legacy["id"])
        body = {"key": "sk-" + legacy["key"]}
        public = "https://yunmaomao.org"
        with (mock.patch.object(gateway, "GATEWAY_ADMIN_HOST", "console.yunmaomao.org"),
              mock.patch.object(gateway, "_fetch_known_models", return_value=[MODEL])):
            for origin in (public, "https://" + gateway.GATEWAY_ADMIN_HOST, ADMIN_HOST):
                client = TestClient(gateway.app, base_url=origin, follow_redirects=False)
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

    def test_model_consecutive_errors_do_not_block_later_requests(self):
        self.assertFalse(hasattr(gateway, "_MODEL_CIRCUIT"))
        self.key = _admin_key(self, "cd-friend")
        orig_client = gateway._client
        try:
            gateway._client = _FakeClient(
                {"error": {"message": "upstream overloaded"}},
                status=503,
            )
            client = TestClient(gateway.app, base_url=ADMIN_HOST)
            for _ in range(5):
                r = client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.key}"},
                    json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}]},
                )
                self.assertEqual(r.status_code, 503)

                self.assertNotEqual(r.json()["error"]["type"], "model_cooldown")
            self.assertEqual(gateway._client.request_count, 5)

            my_page = client.get("/my")
            self.assertEqual(my_page.status_code, 404)

            # 客户端直接选择虚拟模型「查询额度」发消息也能返回自己的额度
            gateway._client = _FakeClient({"data": [{"id": MODEL}]})
            m_list = client.get("/v1/models", headers={"Authorization": f"Bearer {self.key}"}).json()["data"]
            self.assertEqual([m["id"] for m in m_list], [MODEL])
            q_ns = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.key}"},
                json={"model": "查询额度", "messages": [{"role": "user", "content": "1"}]},
            )
            self.assertEqual(q_ns.status_code, 200)
            self.assertIn("cd-friend", q_ns.json()["choices"][0]["message"]["content"])
            q_st = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.key}"},
                json={"model": "查询额度", "stream": True, "messages": [{"role": "user", "content": "1"}]},
            )
            self.assertEqual(q_st.status_code, 200)
            self.assertIn("cd-friend", q_st.text)
        finally:
            gateway._client = orig_client


class TestOpenSourceOutOfBox(unittest.TestCase):
    """验证面向开源用户的 IP 直连管理、后缀规范化与缺失 cloudflared 容错。"""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, GATEWAY_ALLOW_UNLISTED_HOSTS="1"))
        self.enterContext(patch.object(gateway, "GATEWAY_ADMIN_HOST", ""))

    def test_literal_ip_admin_entry_requires_login_and_blocks_cf(self):
        client = TestClient(gateway.app)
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
        self.assertEqual(gateway._normalize_domain_suffix("my.dev"), ".my.dev")
        self.assertEqual(gateway._normalize_domain_suffix(".my.dev"), ".my.dev")
        self.assertEqual(gateway._normalize_domain_suffix("  "), ".example.com")

    def test_quick_tunnel_missing_binary_returns_503_json(self):
        orig_exe = gateway.CLOUDFLARED_EXE
        gateway.CLOUDFLARED_EXE = Path("/nonexistent-dir/cloudflared-missing")

        try:
            client = TestClient(gateway.app, base_url=ADMIN_HOST)
            _lease_login(client)
            r = client.post("/__gateway/quick-url/rotate")
            self.assertEqual(r.status_code, 503)
            body = r.json()
            self.assertFalse(body["success"])
            self.assertIn("cloudflared", body["message"])
        finally:
            gateway.CLOUDFLARED_EXE = orig_exe


    def test_upstream_headers_override_client_auth_headers(self):
        orig = gateway.UPSTREAM_API_KEY
        gateway.UPSTREAM_API_KEY = "sk-internal-test"
        try:
            hdrs = gateway._upstream_headers(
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
            gateway.UPSTREAM_API_KEY = orig

    def test_ipv6_host_parsing_and_quick_allow_admin_toggle(self):
        class _R:
            headers = {"host": "[::1]:3001"}
        self.assertEqual(gateway._host_of(_R()), "::1")

        orig_quick = gateway.QUICK_ALLOW_ADMIN
        orig_url_file = gateway.QUICK_URL_FILE
        gateway.QUICK_URL_FILE = _tmp_path("quick-admin-url.txt")
        gateway.QUICK_URL_FILE.write_text("https://adm-test.trycloudflare.com\n", encoding="utf-8")
        try:
            gateway.QUICK_ALLOW_ADMIN = True
            client = TestClient(gateway.app, base_url="https://adm-test.trycloudflare.com")
            self.assertEqual(client.get("/login").status_code, 200)
            self.assertEqual(client.get("/admin", follow_redirects=False).status_code, 302)
        finally:
            gateway.QUICK_ALLOW_ADMIN = orig_quick
            gateway.QUICK_URL_FILE = orig_url_file

    def test_removed_console_paths_never_reach_engine(self):
        from unittest import mock

        local = TestClient(gateway.app, base_url="http://127.0.0.1:3001")
        public = TestClient(gateway.app, base_url="https://yunmaomao.org")
        admin = TestClient(gateway.app, base_url=ADMIN_HOST)
        _lease_login(admin)
        with (

            mock.patch.object(gateway, "_client", new_callable=mock.AsyncMock) as engine,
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

        admin = TestClient(gateway.app, base_url=ADMIN_HOST)
        self.assertEqual(admin.get("/__gateway/upstream/status", follow_redirects=False).status_code, 401)
        _lease_login(admin)
        with (

            mock.patch.object(gateway, "_client", new_callable=mock.AsyncMock) as engine,
        ):
            engine.get.return_value = httpx.Response(200, json={"status": "ok"})
            response = admin.get("/__gateway/upstream/status")
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["reachable"])
            self.assertIn(f"{gateway.UPSTREAM}/health", [call.args[0] for call in engine.get.await_args_list])

    def test_quick_tunnel_private_portal_access_and_admin_cookie(self):
        orig_quick = gateway.QUICK_ALLOW_ADMIN
        orig_url_file = gateway.QUICK_URL_FILE
        orig_suffix = gateway.DOMAIN_SUFFIX
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        gateway.QUICK_ALLOW_ADMIN = False
        gateway.DOMAIN_SUFFIX = ".example.com"
        gateway.QUICK_URL_FILE = _tmp_path("quick-portal-url.txt")
        gateway.QUICK_URL_FILE.write_text("https://new-abc.trycloudflare.com\n", encoding="utf-8")
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "cafe0123deadbeef"

        try:
            portal_token = gateway._admin_portal_token()
            self.assertEqual(portal_token, "cafe0123deadbeef")

            quick_client = TestClient(gateway.app, base_url="https://new-abc.trycloudflare.com")
            # 1. 未认证朋友访问普通登录/后台或错误私密口令一律 404
            self.assertEqual(quick_client.get("/login").status_code, 404)
            self.assertEqual(quick_client.get("/admin", follow_redirects=False).status_code, 404)
            self.assertEqual(quick_client.get("/upstream/", follow_redirects=False).status_code, 404)
            self.assertEqual(quick_client.get("/portal-wrongtoken0000").status_code, 404)
            self.assertEqual(
                quick_client.post(
                    "/__gateway/login",
                    json={"password": gateway._admin_password(), "portal": "wrongtoken0000"},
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
                json={"password": gateway._admin_password(), "portal": portal_token},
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
            old_client = TestClient(gateway.app, base_url="https://old-expired.trycloudflare.com")
            old_client.cookies.set("gw_admin", cookie_val, domain="old-expired.trycloudflare.com")
            old_client.cookies.set("zy_browser_id", quick_client.cookies["zy_browser_id"],
                                   domain="old-expired.trycloudflare.com")
            self.assertEqual(old_client.get("/admin").status_code, 404)
            self.assertEqual(old_client.get(f"/portal-{portal_token}").status_code, 404)
        finally:
            gateway.QUICK_ALLOW_ADMIN = orig_quick
            gateway.QUICK_URL_FILE = orig_url_file
            gateway.DOMAIN_SUFFIX = orig_suffix
            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    def test_instabox_preview_domain_allowed_when_no_custom_domain_but_cf_ip_still_blocked(self):
        orig_suffix = gateway.DOMAIN_SUFFIX
        try:
            gateway.DOMAIN_SUFFIX = ".example.com"
            preview = TestClient(gateway.app, base_url="https://3001-box.instabox.sh")
            self.assertEqual(preview.get("/login", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 200)
            self.assertEqual(
                preview.get("/admin", headers={"cf-connecting-ip": "1.2.3.4"}, follow_redirects=False).status_code,
                302,
            )

            # 字面 IP 携带 cf-connecting-ip 头部依然拦截，防代理欺骗
            self.assertEqual(
                TestClient(gateway.app, base_url="http://127.0.0.1:3001")
                .get("/login", headers={"cf-connecting-ip": "1.2.3.4"})
                .status_code,
                404,
            )
            self.assertEqual(
                TestClient(gateway.app, base_url="http://192.168.1.50:3001")
                .get("/login", headers={"cf-connecting-ip": "1.2.3.4"})
                .status_code,
                404,
            )

            # 若用户配置了自有域名（非 .example.com），未知外部域名回归 404
            gateway.DOMAIN_SUFFIX = ".custom.dev"
            self.assertEqual(preview.get("/login", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
        finally:
            gateway.DOMAIN_SUFFIX = orig_suffix

    def test_rotate_quick_tunnel_from_quick_host_delays_old_stop_and_returns_portal_url(self):
        from types import SimpleNamespace
        from unittest import mock

        orig_url_file = gateway.QUICK_URL_FILE
        orig_proc = gateway._QUICK_PROC
        orig_log = gateway._ACTIVE_QUICK_LOG
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        gateway.QUICK_URL_FILE = _tmp_path("rot-quick-url.txt")
        gateway.QUICK_URL_FILE.write_text("https://old-abc.trycloudflare.com\n", encoding="utf-8")
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "1122334455667788"

        try:
            # 1. HTTP 入口层：在旧临时域名内点击切换，会传入 delay_stop=5.0 并返回新 portal_url
            quick_adm = TestClient(gateway.app, base_url="https://old-abc.trycloudflare.com")
            _lease_login(quick_adm)
            with mock.patch.object(
                gateway,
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
            gateway._QUICK_PROC = old_proc
            used_log = _tmp_path("rot.alt.log")

            def _fake_start(log_file=None):
                gateway._QUICK_PROC = new_proc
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
                mock.patch.object(gateway, "_start_quick_tunnel", side_effect=_fake_start),
                mock.patch.object(gateway, "_wait_quick_url", return_value="https://new-xyz.trycloudflare.com"),
                mock.patch.object(gateway, "_terminate_proc") as term_mock,
                mock.patch.object(gateway, "_stop_quick_tunnels") as stop_mock,
                mock.patch.object(gateway.threading, "Timer", _FakeTimer),
            ):
                u, err = gateway._rotate_quick_tunnel(delay_stop=5.0)
            self.assertEqual(err, "")
            self.assertEqual(u, "https://new-xyz.trycloudflare.com")
            term_mock.assert_not_called()
            stop_mock.assert_not_called()
            self.assertEqual(len(started_timers), 1)
            self.assertEqual(started_timers[0].interval, 5.0)

            # 若新隧道启动超时，仅回收新进程、不杀原有 old_proc
            gateway._QUICK_PROC = old_proc
            with (
                mock.patch.object(gateway, "_start_quick_tunnel", side_effect=_fake_start),
                mock.patch.object(gateway, "_wait_quick_url", return_value=""),
                mock.patch.object(gateway, "_terminate_proc") as term_mock2,
            ):
                u2, err2 = gateway._rotate_quick_tunnel(delay_stop=5.0)
            self.assertEqual(u2, "")
            self.assertIn("20 秒内没拿到新临时地址", err2)
            term_mock2.assert_called_once_with(new_proc)
            self.assertIs(gateway._QUICK_PROC, old_proc)
        finally:
            gateway.QUICK_URL_FILE = orig_url_file
            gateway._QUICK_PROC = orig_proc
            gateway._ACTIVE_QUICK_LOG = orig_log

            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    def test_portal_login_and_cookie_work_on_preview_domain_even_with_custom_domain_suffix(self):
        orig_suffix = gateway.DOMAIN_SUFFIX
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        gateway.DOMAIN_SUFFIX = ".custom.dev"
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "feedface87654321"

        try:
            # 1. 朋友子域名即使带私密口令或有效 cookie 仍一律 404
            friend = TestClient(gateway.app, base_url="https://friend.custom.dev")
            self.assertEqual(friend.get("/portal-feedface87654321").status_code, 404)
            _lease_login(friend)
            self.assertEqual(friend.get("/admin").status_code, 404)


            # 2. 自定义域名下，预览域名的普通 /login 保持关闭，但 /portal-<令牌>（无论是否带 cf 头）可正常登录并进 /admin
            preview = TestClient(gateway.app, base_url="https://3001-box.instabox.sh")
            self.assertEqual(preview.get("/login", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(preview.get("/portal-feedface87654321").status_code, 200)
            self.assertEqual(
                preview.get("/portal-feedface87654321", headers={"cf-connecting-ip": "1.2.3.4"}).status_code,
                200,
            )
            r_login = preview.post(
                "/__gateway/login",
                headers={"cf-connecting-ip": "1.2.3.4"},
                json={"password": gateway._admin_password(), "portal": "feedface87654321"},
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
            gateway.DOMAIN_SUFFIX = orig_suffix
            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    @patch.object(gateway, "GATEWAY_ADMIN_HOST", "admin.custom.dev")
    def test_trusted_proxy_headers_and_portal_rate_limit_isolation(self):
        from types import SimpleNamespace

        req_local_proxy = SimpleNamespace(
            headers={"x-forwarded-for": "203.0.113.9, 10.0.0.1"},
            client=SimpleNamespace(host="127.0.0.1"),
        )
        self.assertEqual(gateway._client_ip(req_local_proxy), "203.0.113.9")

        req_public_cf_spoof = SimpleNamespace(
            headers={"cf-connecting-ip": "1.2.3.4", "x-forwarded-for": "203.0.113.9"},
            client=SimpleNamespace(host="8.8.8.8"),
        )
        self.assertEqual(gateway._client_ip(req_public_cf_spoof), "8.8.8.8")

        orig_fails = dict(gateway._LOGIN_FAILS)
        orig_portal_env = os.environ.get("GATEWAY_ADMIN_PORTAL_TOKEN")
        orig_suffix = gateway.DOMAIN_SUFFIX
        gateway.DOMAIN_SUFFIX = ".example.com"
        os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = "aabbccdd11223344"
        test_ip = "198.51.100.88"
        gateway._LOGIN_FAILS.pop(f"{test_ip}:login", None)
        gateway._LOGIN_FAILS.pop(f"{test_ip}:portal", None)
        try:
            c = TestClient(gateway.app, base_url="https://" + gateway.GATEWAY_ADMIN_HOST, client=("127.0.0.1", 50000))
            for _ in range(gateway._LOGIN_MAX_FAILS):
                bad = c.post(
                    "/__gateway/login",
                    headers={"cf-connecting-ip": test_ip},
                    json={"password": "wrong-password"},
                )
                self.assertEqual(bad.status_code, 401)
            locked = c.post(
                "/__gateway/login",
                headers={"cf-connecting-ip": test_ip},
                json={"password": gateway._admin_password()},
            )
            self.assertEqual(locked.status_code, 429)
            self.assertIn(".admin_password", locked.text)

            # 同 IP 通过私密 /portal-<令牌> 不受 /login 错误次数连坐
            ok = c.post(
                "/__gateway/login",
                headers={"cf-connecting-ip": test_ip},
                json={"password": gateway._admin_password(), "portal": "aabbccdd11223344"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.json()["success"])
        finally:
            gateway._LOGIN_FAILS.clear()
            gateway._LOGIN_FAILS.update(orig_fails)
            gateway.DOMAIN_SUFFIX = orig_suffix
            if orig_portal_env is None:
                os.environ.pop("GATEWAY_ADMIN_PORTAL_TOKEN", None)
            else:
                os.environ["GATEWAY_ADMIN_PORTAL_TOKEN"] = orig_portal_env

    @patch.object(gateway, "GATEWAY_ADMIN_HOST", "admin.custom.dev")
    def test_security_h1_h2_m1_gateway_hardening(self):
        orig_client = gateway._client
        orig_suffix = gateway.DOMAIN_SUFFIX
        orig_up_admin = gateway.UPSTREAM_ADMIN_PASSWORD
        orig_up_key = gateway.UPSTREAM_API_KEY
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

        gateway._client = _SpyClient()
        gateway.UPSTREAM_API_KEY = "sk-only-inference"
        gateway.UPSTREAM_ADMIN_PASSWORD = ""
        try:
            # 1. _upstream_admin_token 绝不回落复用 UPSTREAM_API_KEY
            orig_env_up_pw = os.environ.pop("GATEWAY_UPSTREAM_ADMIN_PASSWORD", None)
            orig_env_ai_pw = os.environ.pop("AISTUDIO_WEB_PASSWORD", None)
            try:
                self.assertEqual(gateway._upstream_admin_token(), "")
            finally:
                if orig_env_up_pw is not None:
                    os.environ["GATEWAY_UPSTREAM_ADMIN_PASSWORD"] = orig_env_up_pw
                if orig_env_ai_pw is not None:
                    os.environ["AISTUDIO_WEB_PASSWORD"] = orig_env_ai_pw

            # 2. H1: proxy() 对 /api/*、/config、/api-keys 等全部 fail-closed 返回 404，绝不透传上游
            admin_origin = "https://" + gateway.GATEWAY_ADMIN_HOST
            for base in (ADMIN_HOST, admin_origin, "https://3001-box.instabox.sh"):
                c = TestClient(gateway.app, base_url=base)
                self.assertEqual(c.get("/api/accounts").status_code, 404)
                self.assertEqual(c.post("/api/accounts", json={}).status_code, 404)
                self.assertEqual(c.get("/config").status_code, 404)
                self.assertEqual(c.get("/api-keys").status_code, 404)

            gateway.DOMAIN_SUFFIX = ".custom.dev"
            ext = TestClient(gateway.app, base_url="https://unknown.other.org")
            self.assertEqual(ext.get("/config", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(ext.get("/api-keys", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(ext.get("/api/accounts", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 404)
            self.assertEqual(upstream_calls, [])

            # 3. H2: /api/token/ 与 /__gateway/access-info 等管理接口在 127.0.0.1 Host 下无 Cookie 返回 401
            local = TestClient(gateway.app, base_url="http://127.0.0.1:3001", client=("203.0.113.5", 50000))
            self.assertEqual(local.get("/api/token/").status_code, 401)
            self.assertEqual(local.post("/api/token/", json={"name": "hack"}).status_code, 401)
            self.assertEqual(local.get("/__gateway/access-info").status_code, 401)
            self.assertEqual(local.get("/__gateway/cache").status_code, 401)
            # 轻量探活 /healthz 允许放行且无敏感信息
            hz = local.get("/healthz")
            self.assertEqual(hz.status_code, 200)
            self.assertEqual(hz.json(), {"ok": True})

            # 4. M1: 直连公网 IP 伪造 CF-Connecting-IP 不能绕过登录限流
            gateway.DOMAIN_SUFFIX = ".example.com"
            orig_fails = dict(gateway._LOGIN_FAILS)
            gateway._LOGIN_FAILS.pop("198.51.100.77:login", None)
            try:
                pub = TestClient(gateway.app, base_url=admin_origin, client=("198.51.100.77", 50000))
                for idx in range(gateway._LOGIN_MAX_FAILS):
                    r_bad = pub.post(
                        "/__gateway/login",
                        headers={"cf-connecting-ip": f"10.0.0.{idx + 1}"},
                        json={"password": "bad"},
                    )
                    self.assertEqual(r_bad.status_code, 401)
                r_lock = pub.post(
                    "/__gateway/login",
                    headers={"cf-connecting-ip": "10.0.0.99"},
                    json={"password": gateway._admin_password()},
                )
                self.assertEqual(r_lock.status_code, 429)
            finally:
                gateway._LOGIN_FAILS.clear()
                gateway._LOGIN_FAILS.update(orig_fails)

            # 5. M1: HTTPS 下签发 Secure Cookie（gw_admin + gw_csrf）及跨子域 CSRF 拦截
            gateway.DOMAIN_SUFFIX = ".custom.dev"
            adm = TestClient(gateway.app, base_url=admin_origin, client=("127.0.0.1", 50000))
            r_ok = adm.post("/__gateway/login", json={"password": gateway._admin_password()})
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
            gateway._client = orig_client
            gateway.DOMAIN_SUFFIX = orig_suffix
            gateway.UPSTREAM_ADMIN_PASSWORD = orig_up_admin
            gateway.UPSTREAM_API_KEY = orig_up_key


if __name__ == "__main__":
    unittest.main(verbosity=2)
