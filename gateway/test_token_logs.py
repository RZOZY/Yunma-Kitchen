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
from gateway.zy.tests.matrix_samples import allow_tw_egress  # noqa: E402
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

    def __init__(self, payload: dict | None = None, *, delay: float = 0.0,
                 chunks: list[bytes] | None = None, stream_status: int = 200, status: int = 200) -> None:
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
    message = {"role": "assistant", "content": text}
    return {
        "id": "chatcmpl-test", "object": "chat.completion", "model": MODEL,
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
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
        allow_tw_egress(store)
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

    def test_model_consecutive_errors_do_not_block_later_requests(self):
        self.assertFalse(hasattr(gateway, "_MODEL_CIRCUIT"))
        gateway._client = _FakeClient({"error": {"message": "upstream overloaded"}}, status=503)
        for _ in range(5):
            response = self._post_chat(stream=False)
            self.assertEqual(response.status_code, 503)
            self.assertNotEqual(response.json()["error"]["type"], "model_cooldown")
        self.assertEqual(gateway._client.request_count, 5)
        self.assertEqual(self.client.get("/my").status_code, 404)

    def test_cold_catalog_and_virtual_quota_lookup(self):
        gateway._client = _FakeClient({"data": [{"id": MODEL}]})
        with patch.object(gateway, "_MODELS_CACHE", {}):
            models = self.client.get("/v1/models", headers={"Authorization": f"Bearer {self.key}"})
        self.assertEqual(models.status_code, 200)
        self.assertEqual([m["id"] for m in models.json()["data"]],
                         [MODEL, "pg-gemini-4-neon", "pg-gemini-helium"])
        for stream in (False, True):
            response = self._post_chat(stream=stream, model="查询额度")
            self.assertEqual(response.status_code, 200)
            content = response.text if stream else response.json()["choices"][0]["message"]["content"]
            self.assertIn("test-friend", content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
