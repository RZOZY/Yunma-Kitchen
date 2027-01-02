"""请求历史：给 Web 控制台「请求列表」用，**持久化到磁盘**，重启不丢。

只存元数据（时间、模型、端点、状态、耗时、token、凭证），**不存请求/响应正文**——
83k token 的上下文落盘会爆，元数据单条约 300 字节。

存储：
- 内存环形缓冲（容量由 ``AISTUDIO_REQUEST_LOG_MAX`` 决定，默认 1000）
- 磁盘文件 ``data/requests.json``（``AISTUDIO_REQUEST_LOG_FILE`` 可改）
- 写盘用 debounce（2 秒合并）+ 原子写，避免高频请求把磁盘打满
- 启动时由 ``app.py`` 的 lifespan 调 ``load()`` 恢复

环境变量：
  AISTUDIO_REQUEST_LOG_PERSIST=1   是否持久化（0 关闭，纯内存）
  AISTUDIO_REQUEST_LOG_MAX=1000    保留条数上限
  AISTUDIO_REQUEST_LOG_FILE=...    存储路径（默认 data/requests.json）
"""

from __future__ import annotations

import contextvars
import json
import os
import re
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aistudio_api.config import resolve_data_dir
from aistudio_api.infrastructure.gateway.wire_types import GenerationTrace, generation_trace
from aistudio_api.infrastructure.utils.common import atomic_write_json
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("request_log")

DEFAULT_MAX_ENTRIES = 1000

request_lease_id = contextvars.ContextVar("aistudio_request_lease_id", default="")


@contextmanager
def bind_request_lease(lease_id: str) -> Iterator[None]:
    token = request_lease_id.set(lease_id.strip())
    try:
        yield
    finally:
        request_lease_id.reset(token)


def detect_request_source(headers: Any) -> str:
    """区分来自中转站（Tailscale / X-Relay-Source）与本地直连的请求。"""
    if (headers.get("x-relay-source") or "").strip():
        return "中转站"
    host = (headers.get("host") or "").split(":", 1)[0].strip().lower()
    if host.startswith("100.") or (host and host not in {"127.0.0.1", "localhost", "::1"}):
        return "中转站"
    return "本地直连"

# 按请求生命周期传递实际命中的账号 (account_id, email, tier)，避免并发切号时日志归因串号。
_request_account_slot: contextvars.ContextVar[list[str | None] | None] = (
    contextvars.ContextVar("aistudio_request_account_slot", default=None)
)


def begin_request_account() -> tuple[contextvars.Token[list[str | None] | None], list[str | None]]:
    slot: list[str | None] = [None, None, None]
    return _request_account_slot.set(slot), slot


def end_request_account(token: contextvars.Token[list[str | None] | None]) -> None:
    _request_account_slot.reset(token)


def set_request_account(
    account_id: str | None, email: str | None, tier: str | None
) -> None:
    trace = generation_trace.get()
    if trace is not None and trace.count_bindings:
        trace.start_attempt()
    slot = _request_account_slot.get()
    if slot is not None:
        slot[0] = account_id
        slot[1] = email
        slot[2] = tier


def get_request_account(
    slot: list[str | None] | None = None,
) -> tuple[str | None, str | None, str | None]:
    target = slot if slot is not None else _request_account_slot.get()
    if target is None:
        return None, None, None
    return target[0], target[1], target[2]

_lock = threading.Lock()
_entries: deque[dict[str, Any]] = deque(maxlen=DEFAULT_MAX_ENTRIES)
_seq = 0
_loaded = False
_dirty = False
_last_save = 0.0
_save_timer: threading.Timer | None = None


# ------------------------------------------------------------------ 配置


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(10, int(raw.strip()))
    except ValueError:
        return default


def persist_enabled() -> bool:
    return _env_bool("AISTUDIO_REQUEST_LOG_PERSIST", True)


def max_entries() -> int:
    return _env_int("AISTUDIO_REQUEST_LOG_MAX", DEFAULT_MAX_ENTRIES)


def storage_path() -> Path:
    raw = (os.getenv("AISTUDIO_REQUEST_LOG_FILE") or "").strip()
    if raw:
        return Path(raw)
    return resolve_data_dir() / "requests.json"


def _ensure_capacity() -> None:
    """按当前配置调整 deque 容量（只在 load 时调用一次）。"""
    global _entries
    size = max_entries()
    if _entries.maxlen != size:
        _entries = deque(list(_entries)[-size:], maxlen=size)


# ------------------------------------------------------------------ 落盘


def _snapshot() -> dict[str, Any]:
    return {"seq": _seq, "saved_at": time.time(), "entries": list(_entries)}


def save(force: bool = False) -> None:
    """原子写盘。非 force 时 5 秒内不重复写。"""
    global _dirty, _last_save, _save_timer
    if not persist_enabled():
        return
    now = time.time()
    with _lock:
        if force and _save_timer is not None:
            _save_timer.cancel()
            _save_timer = None
        if not _dirty and not force:
            return
        if not force and now - _last_save < 5.0:
            if _save_timer is None or not _save_timer.is_alive():
                _save_timer = threading.Timer(5.0 - (now - _last_save), save)
                _save_timer.daemon = True
                _save_timer.start()
            return
        payload = _snapshot()
        _dirty = False
        _last_save = now
    try:
        atomic_write_json(storage_path(), payload, compact=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("保存请求历史失败 (%s): %s", storage_path(), exc)


def _schedule_save() -> None:
    global _dirty
    if not persist_enabled():
        return
    with _lock:
        _dirty = True
    save()


def is_generation_request(method: str | None, path: str | None) -> bool:
    """仅保留实际生成/决策请求（POST），排除 /v1/models、OPTIONS、:countTokens 等元数据/探活请求。"""
    if str(method or "").upper() != "POST":
        return False
    p = str(path or "")
    if p.startswith("/v1/chat/completions"):
        return True
    if p == "/v1beta/decisions":
        return True
    return p.startswith("/v1beta/") and (
        p.endswith(":generateContent") or p.endswith(":streamGenerateContent")
    )


def load() -> int:
    """启动时恢复历史，返回加载条数。重复调用无副作用。"""
    global _entries, _seq, _loaded
    with _lock:
        if _loaded:
            return len(_entries)
        _loaded = True
    if not persist_enabled():
        return 0

    path = storage_path()
    if not path.is_file():
        logger.info("请求历史文件不存在，从空开始: %s", path)
        return 0

    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取请求历史失败，忽略 (%s): %s", path, exc)
        return 0

    if not isinstance(data, dict):
        logger.warning("请求历史格式异常，忽略: %s", path)
        return 0

    entries = data.get("entries")
    if not isinstance(entries, list):
        return 0

    restored: list[dict[str, Any]] = []
    max_id = 0
    dropped = 0
    for item in entries:
        if not isinstance(item, dict) or "id" not in item:
            continue
        if not is_generation_request(item.get("method"), item.get("path")):
            dropped += 1
            continue
        # 重启前遗留的 streaming 记录标为中断，避免前端一直转
        if item.get("state") == "streaming":
            item["state"] = "done"
            item["ok"] = False
            if not item.get("error"):
                item["error"] = "服务重启，流式请求被中断"
        # 历史遗留：标记为失败但没留下错误详情（早于「流内错误捕获」上线）
        if item.get("ok") is False and not item.get("error"):
            item["error"] = "未捕获到错误详情（该记录早于错误捕获功能上线）"
        # 按新规则重算 ok：200 但正文 0 字（非流式）的历史记录要标红
        if isinstance(item.get("content_chars"), int):
            _recompute_ok(item)
        restored.append(item)
        try:
            max_id = max(max_id, int(item["id"]))
        except (TypeError, ValueError):
            pass

    with _lock:
        _ensure_capacity()
        _entries.clear()
        _entries.extend(restored)
        stored_seq = data.get("seq")
        try:
            _seq = max(max_id, int(stored_seq)) if stored_seq is not None else max_id
        except (TypeError, ValueError):
            _seq = max_id

    if dropped > 0:
        logger.info("已从请求历史清理非生成/测试请求: %d 条", dropped)
        save(force=True)

    logger.info(
        "已加载请求历史: path=%s, 条数=%d, 下一个 id=%d", path, len(restored), _seq + 1
    )
    return len(restored)


# ------------------------------------------------------------------ 读写


def _now_iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


def cycle_reset_hour() -> int:
    """每日统计周期的分界小时（本地时区，默认 16 = 下午 4 点）。"""
    raw = os.getenv("AISTUDIO_QUOTA_RESET_HOUR")
    if raw is None or not raw.strip():
        return 16
    try:
        hour = int(raw.strip())
    except ValueError:
        return 16
    return hour if 0 <= hour <= 23 else 16


def cycle_key_for_ts(ts: float | None = None, *, reset_hour: int | None = None) -> str:
    """返回时间戳所属的「下午四点周期」起始日期（YYYY-MM-DD，本地时区）。"""
    hour = cycle_reset_hour() if reset_hour is None else reset_hour
    dt = datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone()
    if dt.hour < hour:
        dt = dt - timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def _entry_cycle_key(entry: dict[str, Any], *, reset_hour: int) -> str:
    ts = entry.get("ts")
    if isinstance(ts, (int, float)):
        return cycle_key_for_ts(float(ts), reset_hour=reset_hour)
    raw_time = str(entry.get("time") or "").strip()
    if raw_time:
        try:
            dt = datetime.fromisoformat(raw_time)
            if dt.hour < reset_hour:
                dt = dt - timedelta(days=1)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def record(
    *,
    method: str,
    path: str,
    model: str | None,
    status: int,
    duration_ms: float,
    account: str | None = None,
    tier: str | None = None,
    stream: bool = False,
    channel: str = "PG",
    error: str | None = None,
    error_detail: str | None = None,
    state: str = "done",
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    ttft_ms: float | None = None,
    content_chars: int | None = None,
    has_output: bool | None = None,
    prompt_chars: int | None = None,
    user_agent: str | None = None,
    finish_reason: str | None = None,
    source: str | None = None,
    upstream_total_tokens: int = 0,
    upstream_retries: int = 0,
) -> int:
    """写入一条记录，返回 id。"""
    global _seq
    ts = time.time()
    with _lock:
        # 运行期也保证容量跟配置一致（load 之前/未持久化时也能截断）
        if _entries.maxlen != max_entries():
            _ensure_capacity()
        _seq += 1
        empty_non_stream = (
            has_output is False
            or (has_output is None and content_chars == 0)
        ) and stream is False
        entry = {
            "id": _seq,
            "ts": ts,
            "time": _now_iso(ts),
            "method": method,
            "path": path,
            "model": model or "-",
            "status": status,
            # 有 error 就是失败，哪怕 HTTP 状态是 200（保活流/SSE 里夹带错误）
            # 200 但既无正文又无工具/图片输出也算失败
            "ok": 200 <= status < 400 and not error and not empty_non_stream,
            "duration_ms": round(duration_ms, 1),
            "account": account or "-",
            "tier": tier or "-",
            "stream": stream,
            "channel": channel,
            "error": error,
            "error_detail": error_detail,
            "state": state,
            "upstream_total_tokens": upstream_total_tokens,
            "upstream_retries": upstream_retries,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "ttft_ms": ttft_ms,
            # 正文/提示词字符数：用来区分「上游真没返内容」和「只是 usage 没给」
            "content_chars": content_chars,
            "has_output": has_output,
            "prompt_chars": prompt_chars,
            "user_agent": user_agent,
            "finish_reason": finish_reason,
            "source": source or "本地直连",
        }
        _entries.append(entry)
        entry_id = _seq
    _schedule_save()
    return entry_id


def update(entry_id: int, **fields: Any) -> None:
    changed = False
    with _lock:
        for entry in reversed(_entries):
            if entry["id"] == entry_id:
                entry.update(fields)
                # 内容长度/错误是在 record 之后才补上的，所以要重算 ok，
                # 否则「200 但正文 0 字」会一直显示成绿色的成功。
                if "content_chars" in fields or "has_output" in fields or "error" in fields:
                    _recompute_ok(entry)
                changed = True
                break
    if changed:
        _schedule_save()


def _recompute_ok(entry: dict[str, Any]) -> None:
    """按当前字段重算 ok：200 且无错误，且非流式时不能既无正文又无结构化输出。"""
    status = entry.get("status") or 0
    has_error = bool(entry.get("error"))
    cc = entry.get("content_chars")
    has_output = entry.get("has_output")
    stream = bool(entry.get("stream"))
    empty_non_stream = (
        has_output is False
        or (has_output is None and cc == 0)
    ) and stream is False
    entry["ok"] = 200 <= status < 400 and not has_error and not empty_non_stream


def list_entries(
    limit: int = 100,
    after_id: int = 0,
    cycle: str | None = None,
) -> list[dict[str, Any]]:
    target_cycle = (cycle or "").strip()
    reset_hour = cycle_reset_hour()
    with _lock:
        items = [
            dict(e)
            for e in _entries
            if e["id"] > after_id
            and (
                not target_cycle
                or target_cycle == "all"
                or _entry_cycle_key(e, reset_hour=reset_hour) == target_cycle
            )
        ]
    items.reverse()
    return items[:limit]


def get(entry_id: int) -> dict[str, Any] | None:
    with _lock:
        for entry in _entries:
            if entry["id"] == entry_id:
                return dict(entry)
    return None


def clear() -> None:
    """清空内存 + 磁盘。"""
    with _lock:
        _entries.clear()
    save(force=True)


def stats() -> dict[str, Any]:
    reset_hour = cycle_reset_hour()
    with _lock:
        items = list(_entries)
    total = len(items)
    ok = sum(1 for e in items if e["ok"])
    errors = total - ok
    avg = sum(e["duration_ms"] for e in items) / total if total else 0.0
    ttfts = [e["ttft_ms"] for e in items if e.get("ttft_ms")]
    cycle_buckets: dict[str, list[int]] = {}
    for e in items:
        ckey = _entry_cycle_key(e, reset_hour=reset_hour)
        if not ckey:
            continue
        bucket = cycle_buckets.setdefault(ckey, [0, 0])
        bucket[0] += 1
        if e.get("ok"):
            bucket[1] += 1
    cycles = [
        {"key": k, "total": v[0], "ok": v[1], "errors": v[0] - v[1]}
        for k, v in sorted(cycle_buckets.items(), reverse=True)
    ]
    return {
        "total": total,
        "ok": ok,
        "errors": errors,
        "avg_ms": round(avg, 1),
        "avg_ttft_ms": round(sum(ttfts) / len(ttfts), 1) if ttfts else None,
        "capacity": max_entries(),
        "persisted": persist_enabled(),
        "storage": str(storage_path()),
        "cycle_reset_hour": reset_hour,
        "current_cycle": cycle_key_for_ts(reset_hour=reset_hour),
        "cycles": cycles,
    }


def extract_stream_error(text: str) -> str | None:
    """从 SSE / 响应文本里找「上游错误」的**简短描述**。"""
    short, _ = extract_error_info(text)
    return short


def extract_error_info(text: str) -> tuple[str | None, str | None]:
    """返回 ``(简短描述, 完整错误报文)``。

    HTTP 状态码在流式里早就发出去了（200），错误只能藏在帧里：
      - OpenAI 兼容层：``data: {"error":{"message":...,"code":...}}``
      - Gemini 原生：  ``data: {"error":{"code":...,"message":...}}``
      - 被安全策略拦下：``"finishReason":"SAFETY"`` 等
    """
    if not text:
        return None, None

    # 1) 显式 error 帧（取最后一个，并保留原始片段）
    last_short: str | None = None
    last_blob: str | None = None
    for match in re.finditer(r'"error"\s*:\s*\{', text):
        start = match.end() - 1
        depth = 0
        end = min(len(text), start + 4000)
        for idx in range(start, min(len(text), start + 4000)):
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        blob = text[start:end]
        msg = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.){1,600})"', blob)
        code = re.search(r'"code"\s*:\s*"?([A-Za-z0-9_\-]{1,20})"?', blob)
        status = re.search(r'"status"\s*:\s*"([A-Za-z_]{1,40})"', blob)
        parts = []
        if code:
            parts.append(f"[{code.group(1)}]")
        if status:
            parts.append(f"({status.group(1)})")
        if msg:
            parts.append(msg.group(1).replace('\\"', '"').replace("\\n", " "))
        last_short = " ".join(parts) if parts else blob[:300]
        last_blob = blob
    if last_short:
        return last_short, last_blob

    # 2) 显式字符串 error（如 "error":"..."）
    str_err = re.search(r'"error"\s*:\s*"((?:[^"\\]|\\.){1,600})"', text)
    if str_err:
        msg_txt = str_err.group(1).replace('\\"', '"').replace("\\n", " ")
        return msg_txt, msg_txt

    # 3) 被拦截的结束原因
    for reason in ("SAFETY", "PROHIBITED_CONTENT", "RECITATION", "BLOCKLIST", "SPII"):
        if f'"finishReason": "{reason}"' in text or f'"finishReason":"{reason}"' in text:
            short = f"上游拦截: finishReason={reason}"
            return short, short
    return None, None


def extract_error_status(text: str) -> int | None:
    """从错误报文/描述里推断对齐的 HTTP 状态码（400~599）。"""
    if not text:
        return None
    m = re.search(r'"(?:code|status)"\s*:\s*"?([45]\d{2})"?', text)
    if m:
        return int(m.group(1))
    m2 = re.search(r'\[([45]\d{2})\]', text)
    if m2:
        return int(m2.group(1))
    low = text.lower()
    if any(k in low for k in ("concurrency_limit", "rate_limit", "resource_exhausted", "too many requests", "配额")):
        return 429
    if any(k in low for k in ("service unavailable", "service is currently unavailable", "unavailable", "overloaded")):
        return 503
    if any(k in low for k in ("unauthenticated", "invalid api key", "invalid or missing api key")):
        return 401
    if any(k in low for k in ("permission_denied", "permission denied", "forbidden")):
        return 403
    if any(k in low for k in ("not_found", "not found")):
        return 404
    if any(k in low for k in ("deadline_exceeded", "timed out", "timeout")):
        return 504
    if any(k in low for k in ("invalid_argument", "bad request")):
        return 400
    return 502


def extract_usage(text: str) -> tuple[int | None, int | None]:
    """从响应文本里抠 (输入 token, 输出 token)。

    兼容两种形状：
      Gemini  ``"usageMetadata":{"promptTokenCount":N,"candidatesTokenCount":M,"thoughtsTokenCount":T}``
      OpenAI  ``"usage":{"prompt_tokens":N,"completion_tokens":M}``
    取最后一次出现（流式里 usage 在尾包）。
    """
    if not text:
        return None, None

    prompt = candidates = thoughts = None
    for match in re.finditer(r'"promptTokenCount"\s*:\s*(\d+)', text):
        prompt = int(match.group(1))
    for match in re.finditer(r'"candidatesTokenCount"\s*:\s*(\d+)', text):
        candidates = int(match.group(1))
    for match in re.finditer(r'"thoughtsTokenCount"\s*:\s*(\d+)', text):
        thoughts = int(match.group(1))

    if prompt is None:
        for match in re.finditer(r'"prompt_tokens"\s*:\s*(\d+)', text):
            prompt = int(match.group(1))
    if candidates is None:
        for match in re.finditer(r'"completion_tokens"\s*:\s*(\d+)', text):
            candidates = int(match.group(1))

    out: int | None = None
    if candidates is not None or thoughts is not None:
        out = (candidates or 0) + (thoughts or 0)
    return prompt, out


def _inspect_non_stream_payload(
    raw_text: str,
) -> tuple[str | None, bool, dict[str, object] | None]:
    """解析非流式 JSON 响应的 (finish_reason, has_output, gemini_usage)。"""

    text = (raw_text or "").strip()
    if not text:
        return None, False, None
    try:
        obj = json.loads(text)
    except ValueError:
        return None, False, None
    if not isinstance(obj, dict):
        return None, False, None

    usage_meta = obj.get("usageMetadata") if isinstance(obj.get("usageMetadata"), dict) else None

    choices = obj.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        ch = choices[0]
        fr = ch.get("finish_reason")
        msg = ch.get("message") if isinstance(ch.get("message"), dict) else {}
        has_out = bool(
            msg.get("content")
            or msg.get("reasoning_content")
            or msg.get("tool_calls")
            or str(fr or "").lower() == "content_filter"
        )
        return (str(fr) if fr else None), has_out, usage_meta

    cands = obj.get("candidates")
    if isinstance(cands, list) and cands and isinstance(cands[0], dict):
        cand = cands[0]
        fr = cand.get("finishReason")
        content = cand.get("content") if isinstance(cand.get("content"), dict) else {}
        parts = content.get("parts") if isinstance(content.get("parts"), list) else []
        has_out = any(
            isinstance(p, dict)
            and (
                bool(p.get("text"))
                or p.get("functionCall") is not None
                or p.get("inlineData") is not None
                or p.get("executableCode") is not None
                or p.get("codeExecutionResult") is not None
            )
            for p in parts
        ) or str(fr or "").upper() in {
            "SAFETY",
            "RECITATION",
            "BLOCKLIST",
            "PROHIBITED_CONTENT",
            "SPII",
            "IMAGE_SAFETY",
        }
        return (str(fr) if fr else None), has_out, usage_meta

    if isinstance(obj.get("answers"), dict):
        return "STOP", True, usage_meta

    return None, False, usage_meta


def upstream_fields(trace: GenerationTrace) -> dict[str, int]:
    return {
        "upstream_total_tokens": trace.previous_tokens + trace.current_tokens,
        "upstream_retries": max(0, trace.attempts - 1),
    }


def _observe_payload(trace: GenerationTrace, text: str) -> None:
    # Only trust structured usage from the upstream, never generated text.
    try:
        obj = json.loads(text)
        if not isinstance(obj, dict):
            return
        usage = obj.get("usageMetadata") or obj.get("usage")
        if not isinstance(usage, dict):
            return
        total = int(usage.get("totalTokenCount") or usage.get("total_tokens") or 0)
        prompt = int(usage.get("promptTokenCount") or usage.get("prompt_tokens") or 0)
        output = int(usage.get("candidatesTokenCount") or usage.get("completion_tokens") or 0)
        trace.observe(max(total, prompt + output + int(usage.get("thoughtsTokenCount") or 0)))
    except (TypeError, ValueError, OverflowError):
        return


def upstream_trailer(trace: GenerationTrace) -> bytes:
    from aistudio_api.api.state import runtime_state

    fields = upstream_fields(trace)
    data: dict[str, int | str] = {
        "physical_tokens": fields["upstream_total_tokens"], "retries": fields["upstream_retries"],
    }
    # Healing can change the pool after the response headers have been sent.
    rotator = runtime_state.rotator
    if rotator is not None:
        data["pool_state_version"] = rotator.state_version_token()
    return (": zy-upstream-meta " + json.dumps(data, separators=(",", ":")) + "\n\n").encode()


async def log_generation_response(
    response, *, trace: GenerationTrace, elapsed_ms: float, account, credential: str,
    session_key: str, include_upstream_meta: bool = False, **metadata: Any,
) -> str | None:
    """Attach final accounting at the HTTP boundary after all response transforms."""
    from aistudio_api.application import response_cache

    streaming = "text/event-stream" in response.headers.get("content-type", "")
    cache_hit = response.headers.get("x-aistudio-cache", "").lower() == "hit"
    local = metadata["source"] == "本地直连"
    model = metadata["model"] or ""
    _, email, tier = account()

    def save_cache(text, finish, usage=None):
        if local and not cache_hit and text and model:
            response_cache.bind_scope(account()[0], credential, session_key)
            response_cache.save(response_cache.normalize_model(model), text, finish_reason=finish,
                                usage=usage, entry_id=entry_id)

    if not streaming:
        # Gemini may send leading JSON whitespace while waiting for generation.
        # The final headers must be set before ASGI starts the downstream response.
        raw = b"".join([part async for part in response.body_iterator])

        async def replay():
            yield raw

        response.body_iterator = replay()
        body = raw.decode("utf-8", "replace")
        if not cache_hit and not trace.current_tokens:
            _observe_payload(trace, body)
        fields = upstream_fields(trace)
        response.headers["X-Upstream-Physical-Tokens"] = str(fields["upstream_total_tokens"])
        response.headers["X-Upstream-Retry-Count"] = str(fields["upstream_retries"])
        prompt, output = extract_usage(body)
        error, detail = extract_error_info(body)
        if not error and response.status_code >= 400:
            error, detail = body[:300] or f"HTTP {response.status_code}", body[:4000]
        _, email, tier = account()
        entry_id = record(**metadata, **fields, status=response.status_code, account=email, tier=tier,
                          duration_ms=elapsed_ms, tokens_in=prompt, tokens_out=output,
                          error=error, error_detail=detail)
        if entry_id is not None and not error:
            try:
                text, finish = response_cache.extract_text(body)
                reason, has_output, usage = _inspect_non_stream_payload(body)
                update(entry_id, content_chars=len(text or ""), has_output=has_output or bool(text),
                       finish_reason=reason or finish)
                save_cache(text, finish or reason, usage)
            except Exception as exc:
                logger.debug("保存响应缓存失败: %s", exc)
        return body

    metadata["stream"] = True
    entry_id = record(**metadata, status=response.status_code, account=email, tier=tier,
                      duration_ms=elapsed_ms, state="streaming")
    original = response.body_iterator
    started = time.perf_counter()

    async def tee():
        tail, prefix = bytearray(), bytearray()
        first_ms = failure = None
        try:
            async for chunk in original:
                data = chunk if isinstance(chunk, bytes) else str(chunk).encode()
                if first_ms is None and data.strip():
                    first_ms = round((time.perf_counter() - started) * 1000 + elapsed_ms, 1)
                tail.extend(data)
                del tail[:-65536]
                if len(prefix) < 512 * 1024:
                    prefix.extend(data[:512 * 1024 - len(prefix)])
                yield chunk
        except Exception as exc:
            failure = str(exc)
            raise
        finally:
            end = tail.decode("utf-8", "replace")
            if not cache_hit and not trace.current_tokens:
                for line in end.splitlines():
                    if line.startswith("data:") and "usage" in line:
                        _observe_payload(trace, line[5:])
            prompt, output = extract_usage(end)
            error, detail = extract_error_info(end)
            error, detail = failure or error, detail or failure
            body = prefix.decode("utf-8", "replace")
            text, finish = "", None
            try:
                text, finish = response_cache.extract_text(body)
            except Exception as exc:
                logger.debug("解析流式正文失败: %s", exc)
            has_output = bool(text) or any(marker in body for marker in (
                '"functionCall"', '"tool_calls"', '"inlineData"', '"reasoning_content"',
            ))
            if not error and not has_output and not finish:
                error = "上游流式返回空回复（无正文且无结束原因）"
                detail = end[:1000] if end.strip() else error
            _, final_email, final_tier = account()
            status = response.status_code
            if error and 200 <= status < 400:
                status = extract_error_status(detail or error or end) or status
            seconds = time.perf_counter() - started
            if entry_id is not None:
                update(entry_id, **upstream_fields(trace), status=status,
                       duration_ms=round(seconds * 1000 + elapsed_ms, 1), state="done",
                       error=error, error_detail=detail, ttft_ms=first_ms, tokens_in=prompt,
                       tokens_out=output, content_chars=len(text or ""), has_output=has_output,
                       finish_reason=finish, account=final_email or email or "-", tier=final_tier or tier or "-")
                if not error and not cache_hit:
                    if model.startswith("抗截断-") and seconds > 100:
                        logger.warning("工具包裹请求耗时 %.0f 秒，长正文建议改用「续写-%s」", seconds, model[4:])
                    try:
                        save_cache(text, finish)
                    except Exception as exc:
                        logger.debug("保存流式响应缓存失败: %s", exc)
        # Some SDKs parse every nonempty SSE line as JSON, including comments.
        if include_upstream_meta:
            yield upstream_trailer(trace)

    if "content-length" in response.headers:
        del response.headers["content-length"]
    response.body_iterator = tee()
    return None
