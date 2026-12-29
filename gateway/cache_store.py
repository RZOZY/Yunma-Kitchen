"""按 (API Key, 模型) 缓存「最新一次成功响应」。

为什么放在网关而不是 aistudio-api：
    aistudio-api 只认一个内部 key（new-api-internal），所有朋友的请求到它那层
    都是同一个身份，无法区分是谁发的。它的 response_cache 键只有 model，
    是全局共享的——这正是「武装响应缓存后下一位朋友会拿到上一位正文」的根源。
    只有网关能同时看到下游真实 token 和 model，所以隔离必须做在这里。

语义：
    每个 (key, model) 只保留**最新一次**成功响应的完整正文，新响应覆盖旧响应。
    默认**只存不重放**（避免答非所问）；重放必须显式 arm，且一次性、带 TTL。

安全：
    落盘只存 key 的 sha256 前 16 位，不保存明文 key。

环境变量：
    GATEWAY_CACHE=1                是否启用（0 关闭）
    GATEWAY_CACHE_FILE=...         存储路径，默认 ./cache/responses.json
    GATEWAY_CACHE_MAX_ENTRIES=500  条目上限，超出按 saved_at 淘汰最旧
    GATEWAY_CACHE_MAX_CHARS=200000 单条正文上限，超出截断（防爆盘）
    GATEWAY_CACHE_TTL=1800         arm 有效期（秒）
"""

from __future__ import annotations

import tempfile
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_CACHE: dict[str, dict[str, Any]] = {}
_LOADED = False


# ------------------------------------------------------------------ 配置


def enabled() -> bool:
    raw = os.getenv("GATEWAY_CACHE")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def storage_path() -> Path:
    raw = (os.getenv("GATEWAY_CACHE_FILE") or "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent / "cache" / "responses.json"


def ttl_seconds() -> int:
    return _int_env("GATEWAY_CACHE_TTL", 1800)


# ------------------------------------------------------------------ key


def key_id(api_key: str) -> str:
    """把明文 key 变成稳定、不可逆的短标识。"""
    if not api_key:
        return "anonymous"
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def _base_model(model: str) -> str:
    text = str(model or "-")
    for prefix in ("流式扛截断-", "抗截断-"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text or "-"


def _slot(api_key: str, model: str) -> str:
    return "%s|%s" % (key_id(api_key), _base_model(model))


# ------------------------------------------------------------------ 持久化


def _bodies():
    return storage_path().with_name(storage_path().name + ".bodies")


def _store_body(slot, text):
    folder = _bodies()
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        stream.write(text.encode("utf8"))
    return {"body": Path(stream.name).name, "chars": len(text), "preview": text[:120]}


def _read_body(item):
    name = item.get("body", "")
    if not name or Path(name).name != name:
        return None
    try:
        return dict(item, text=(_bodies() / name).read_text("utf8"))
    except (OSError, UnicodeError):
        return None


def _prune_bodies(index):
    keep = {item.get("body") for item in index.values()}
    for path in _bodies().glob("tmp*"):
        if path.name not in keep and path.is_file():
            path.unlink(missing_ok=True)


def _persist() -> None:
    if not enabled():
        return
    try:
        path = storage_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        raw = json.dumps(_CACHE, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        _prune_bodies(_CACHE)
    except Exception:
        pass


def load() -> int:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return len(_CACHE)
        _LOADED = True
    if not enabled():
        return 0
    path = storage_path()
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    if isinstance(data, dict):
        with _LOCK:
            for slot, item in data.items():
                if not isinstance(item, dict):
                    continue
                if isinstance(item.get("text"), str):
                    item.update(_store_body(slot, item.pop("text")))
                if item.get("body"):
                    _CACHE[str(slot)] = item
            _persist()
    return len(_CACHE)


# ------------------------------------------------------------------ 写


def save(
    api_key: str,
    model: str,
    text: str,
    *,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
    request_hash: str | None = None,
    is_stream: bool = False,
) -> None:
    """记录该 (key, model) 最新一次成功响应的正文。"""
    if not enabled() or not text:
        return
    max_chars = _int_env("GATEWAY_CACHE_MAX_CHARS", 200000)
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars]

    slot = _slot(api_key, model)
    with _LOCK:
        prev = _CACHE.get(slot) or {}
        _CACHE[slot] = {
            "key_id": key_id(api_key),
            "model": model,
            **_store_body(slot, text),
            "finish_reason": finish_reason,
            "usage": usage,
            "request_hash": request_hash,
            "is_stream": is_stream,
            "saved_at": time.time(),
            # 覆盖时保留 arm（用户可能先 arm 再被新响应刷新）
            "armed_at": prev.get("armed_at"),
            "seq": int(prev.get("seq") or 0) + 1,
        }
        _evict_locked()
        _persist()


def _evict_locked() -> None:
    limit = _int_env("GATEWAY_CACHE_MAX_ENTRIES", 500)
    if limit <= 0 or len(_CACHE) <= limit:
        return
    ordered = sorted(_CACHE.items(), key=lambda kv: kv[1].get("saved_at") or 0)
    for slot, _ in ordered[: len(_CACHE) - limit]:
        _CACHE.pop(slot, None)


# ------------------------------------------------------------------ arm / 重放


def _armed(item: dict[str, Any]) -> bool:
    armed_at = item.get("armed_at")
    if not armed_at:
        return False
    ttl = ttl_seconds()
    if ttl and time.time() - float(armed_at) > ttl:
        return False
    return True


def arm(api_key: str, model: str) -> dict[str, Any] | None:
    slot = _slot(api_key, model)
    with _LOCK:
        item = _CACHE.get(slot)
        if not item:
            return None
        item["armed_at"] = time.time()
        _persist()
        return _public(item)


def disarm(api_key: str, model: str) -> bool:
    slot = _slot(api_key, model)
    with _LOCK:
        item = _CACHE.get(slot)
        if not item:
            return False
        item["armed_at"] = None
        _persist()
        return True


def peek(api_key: str, model: str) -> dict[str, Any] | None:
    slot = _slot(api_key, model)
    with _LOCK:
        item = _CACHE.get(slot)
        return _public(item) if item else None


def take(api_key: str, model: str) -> dict[str, Any] | None:
    """若已 arm 且未过期，返回缓存并解除 arm（一次性）。"""
    if not enabled():
        return None
    slot = _slot(api_key, model)
    with _LOCK:
        item = _CACHE.get(slot)
        if not item or not _armed(item):
            return None
        item["armed_at"] = None
        _persist()
        out = _public(item)
        if out is not None:
            out["armed"] = False
        return out


# ------------------------------------------------------------------ 读


def _public(item: dict[str, Any]) -> dict[str, Any] | None:
    out = _read_body(item)
    if out is not None:
        out["armed"] = _armed(item)
    return out


def list_all() -> list[dict[str, Any]]:
    with _LOCK:
        items = []
        for slot, item in _CACHE.items():
            row = dict(item, slot=slot, armed=_armed(item))
            row.pop("body", None)
            items.append(row)
    items.sort(key=lambda x: x.get("saved_at") or 0, reverse=True)
    return items


def stats() -> dict[str, Any]:
    with _LOCK:
        total_chars = sum(i.get("chars", 0) for i in _CACHE.values())
        armed = sum(1 for i in _CACHE.values() if _armed(i))
        models = sorted({i.get("model") or "-" for i in _CACHE.values()})
        keys = {i.get("key_id") for i in _CACHE.values()}
    return {
        "enabled": enabled(),
        "entries": len(_CACHE),
        "keys": len(keys),
        "armed": armed,
        "total_chars": total_chars,
        "models": models,
        "file": str(storage_path()),
    }


def clear(
    api_key: str | None = None,
    model: str | None = None,
    key_id_val: str | None = None,
) -> int:
    with _LOCK:
        if key_id_val and model:
            slot = f"{key_id_val}|{_base_model(model)}"
            removed = 1 if _CACHE.pop(slot, None) else 0
        elif key_id_val:
            slots = [s for s, i in _CACHE.items() if i.get("key_id") == key_id_val]
            for s in slots:
                _CACHE.pop(s, None)
            removed = len(slots)
        elif api_key and model:
            removed = 1 if _CACHE.pop(_slot(api_key, model), None) else 0
        elif api_key:
            kid = key_id(api_key)
            slots = [s for s, i in _CACHE.items() if i.get("key_id") == kid]
            for s in slots:
                _CACHE.pop(s, None)
            removed = len(slots)
        else:
            removed = len(_CACHE)
            _CACHE.clear()
        _persist()
        return removed


# ------------------------------------------------------------------ usage 规范化


def _number(raw: dict[str, Any], *keys: str) -> int | None:
    """按顺序取第一个可用的非负数字段；bool / 负数 / 非数字都跳过。"""
    for key in keys:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value < 0:
            continue
        return int(value)
    return None


def normalize_usage(raw_usage: object) -> dict[str, int] | None:
    """把各家 usage 统一成 {prompt_tokens, completion_tokens, total_tokens}。

    兼容 OpenAI（prompt/completion/total，也容忍 input_tokens/output_tokens 写法）
    与 Gemini（promptTokenCount / candidatesTokenCount + thoughtsTokenCount /
    totalTokenCount，思考 token 计入输出）。一个有效数字都没有时返回 None，
    避免把「上游没给 usage」伪装成 0。
    """
    if not isinstance(raw_usage, dict):
        return None
    prompt = _number(raw_usage, "prompt_tokens", "input_tokens", "promptTokenCount")
    completion = _number(raw_usage, "completion_tokens", "output_tokens")
    if completion is None:
        candidates = _number(raw_usage, "candidatesTokenCount", "visible_tokens")
        thoughts = _number(raw_usage, "thoughtsTokenCount", "reasoning_tokens")
        if candidates is not None or thoughts is not None:
            completion = (candidates or 0) + (thoughts or 0)
    total = _number(raw_usage, "total_tokens", "totalTokenCount")
    if prompt is None and completion is None and total is None:
        return None
    prompt = prompt or 0
    completion = completion or 0
    total = max(total or 0, prompt + completion)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


# ------------------------------------------------------------------ 正文提取


def _decode(raw: bytes | str) -> str:
    return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw


def _from_reply_obj(
    obj: dict[str, Any],
) -> tuple[str, str | None, dict[str, int] | None]:
    usage = normalize_usage(obj.get("usage")) or normalize_usage(
        obj.get("usageMetadata")
    )
    candidates = obj.get("candidates")
    candidate = candidates[0] if isinstance(candidates, list) and candidates else None
    if not isinstance(candidate, dict):
        body, finish = _from_openai_obj(obj)
        return body, finish, usage

    reason = candidate.get("finishReason")
    finish = reason if isinstance(reason, str) else None
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return "", finish, usage
    body = "".join(
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and not part.get("thought")
        and isinstance(part.get("text"), str)
    )
    return body, finish, usage


def _iter_sse_data(raw_text: str, *, strip_bom: bool = True):
    """Assemble data fields before interpreting the event as JSON or a terminator."""
    if strip_bom:
        raw_text = raw_text.removeprefix("\ufeff")
    # Only CRLF, CR and LF end SSE lines. Unicode separators can be JSON string data.
    for block in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n\n"):
        data_lines = []
        for raw_line in block.split("\n"):
            if raw_line == "data":
                data_lines.append("")
            elif raw_line.startswith("data:"):
                data_lines.append(raw_line[5:].removeprefix(" "))
        if data_lines:
            yield "\n".join(data_lines)


def is_sse_done(raw: bytes | str, *, strip_bom: bool = True) -> bool:
    """Only a single exact [DONE] payload terminates the stream."""
    payloads = _iter_sse_data(_decode(raw), strip_bom=strip_bom)
    return next(payloads, None) == "[DONE]" and next(payloads, None) is None


def _iter_sse_json(raw_text: str, *, strip_bom: bool = True):
    """Decode each nonempty, nonterminal payload exactly once."""
    for payload in _iter_sse_data(raw_text, strip_bom=strip_bom):
        if payload == "[DONE]" or not payload.strip(" \t\r\n"):
            continue
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        yield obj


def extract_reply(raw: bytes | str, *, strip_bom: bool = True) -> tuple[str, str | None, dict[str, int] | None]:
    """从 OpenAI 或 Gemini 的 JSON 与 SSE 中提取可见正文、结束原因和用量。

    非流式：正文可能为空（纯 tool_calls），usage 照样要拿到。
    流式：末尾常有一个 choices 为空、只带 usage 的分片，必须单独识别。
    """
    text = _decode(raw)
    stripped = (text.removeprefix("\ufeff") if strip_bom else text).strip()
    if not stripped:
        return "", None, None

    # 非流式整体 JSON
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            return _from_reply_obj(obj)

    # SSE 逐帧：usage 取最后一个非空结果
    parts: list[str] = []
    finish: str | None = None
    usage: dict[str, int] | None = None
    for obj in _iter_sse_json(text, strip_bom=strip_bom):
        if not isinstance(obj, dict) or "error" in obj:
            continue
        body, reason, found = _from_reply_obj(obj)
        if found:
            usage = found
        if body:
            parts.append(body)
        if reason:
            finish = reason
    return "".join(parts), finish, usage


def extract_text(raw: bytes | str) -> tuple[str, str | None]:
    """从响应原文提取助手正文与 finish_reason（复用 extract_reply，不重复解析）。"""
    text, finish, _ = extract_reply(raw)
    return text, finish


# ------------------------------------------------------------------ 错误与工具调用


def _int_code(value: Any) -> int | None:
    """错误码转 int：容忍数字字符串；bool / 非数字返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return None
    return None


def _error_payload(obj: object) -> dict[str, Any] | None:
    """从一帧 JSON 里取非空 error 对象（字符串形式也兼容）。"""
    if not isinstance(obj, dict):
        return None
    err = obj.get("error")
    if isinstance(err, str):
        return {"message": err} if err else None
    if isinstance(err, dict) and err:
        return err
    return None


def _error_tuple(err: dict[str, Any]) -> tuple[int, str, str]:
    code = _int_code(err.get("code"))
    if code is None or code < 400:
        code = 502
    err_type = str(err.get("type") or "").strip() or "upstream_error"
    message = str(err.get("message") or "")
    return code, err_type, message


def extract_error(raw: bytes | str, *, strip_bom: bool = True) -> tuple[int, str, str] | None:
    """提取上游错误 (code, type, message)，兼容非流式 JSON 与 SSE 的 data: 帧。

    只在真的存在非空 error 对象时返回；code 不是有效错误码（>=400）时落到 502。
    """
    text = _decode(raw)
    stripped = (text.removeprefix("\ufeff") if strip_bom else text).strip()
    if not stripped:
        return None

    # 非流式整体 JSON
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except ValueError:
            obj = None
        err = _error_payload(obj)
        if err:
            return _error_tuple(err)

    # SSE 逐帧：取第一个非空 error
    for obj in _iter_sse_json(text, strip_bom=strip_bom):
        err = _error_payload(obj)
        if err:
            return _error_tuple(err)
    return None


def _tool_calls_in(obj: dict[str, Any]) -> bool:
    choices = obj.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        for holder_key in ("delta", "message"):
            holder = choice.get(holder_key)
            if not isinstance(holder, dict):
                continue
            if holder.get("tool_calls") or holder.get("function_call"):
                return True
    return False


def has_tool_calls(raw: bytes | str, *, strip_bom: bool = True) -> bool:
    """响应里是否出现 tool_calls / function_call。

    用来区分「纯工具调用（正文本来就为空）」与「上游真的返回了空流」，
    否则前者会被误判成空回复。
    """
    text = _decode(raw)
    stripped = (text.removeprefix("\ufeff") if strip_bom else text).strip()
    if not stripped:
        return False

    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and _tool_calls_in(obj):
            return True

    return any(isinstance(obj, dict) and _tool_calls_in(obj) for obj in _iter_sse_json(text, strip_bom=strip_bom))


def _from_openai_obj(obj: dict[str, Any]) -> tuple[str, str | None]:
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", None
    choice = choices[0]
    if not isinstance(choice, dict):
        return "", None
    reason = choice.get("finish_reason")
    finish = reason if isinstance(reason, str) else None
    for holder in (choice.get("delta"), choice.get("message")):
        if isinstance(holder, dict):
            content = holder.get("content")
            if isinstance(content, str):
                return content, finish
    return "", finish


def request_hash(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()[:16]
