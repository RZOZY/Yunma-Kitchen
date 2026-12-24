"""按模型缓存「最近一次成功响应」，并支持一次性「重放」。

用途（用户需求）：
    在请求明细里展开某条记录 → 把它的正文存为该模型的「下次响应」。
    之后**下一次**调用该模型时不再打 Google，直接把缓存内容发回去。

设计：
- 每个模型（按真实模型名，忽略 ``抗截断-`` 前缀）保留**最新一次成功响应**的正文。
- 手动 arm 后，下一次请求命中缓存并**自动解除**（一次性），避免客户端一直拿旧内容。
- arm 有 TTL（默认 30 分钟），过期自动失效，防止忘了关。
- 落盘到 ``data/response_cache.json``，重启不丢；arm 状态也一并保存。

环境变量：
    AISTUDIO_RESPONSE_CACHE=1        是否启用（0 关闭）
    AISTUDIO_RESPONSE_CACHE_TTL=1800 arm 有效期（秒）
    AISTUDIO_RESPONSE_CACHE_FILE=...  存储路径
"""

from __future__ import annotations

import hashlib
import tempfile
from contextvars import ContextVar
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from aistudio_api.config import resolve_data_dir
from aistudio_api.infrastructure.utils.common import atomic_write_json
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("response_cache")

_lock = threading.Lock()
CACHE_SUFFIX = "-缓存"
_scope = ContextVar("cache_scope", default="")


def bind_scope(account_id, credential, session=""):
    raw = json.dumps([account_id, credential, session])
    _scope.set(hashlib.sha256(raw.encode()).hexdigest())


def _key(model):
    return _scope.get() + "|" + (model or "-")


_cache: dict[str, dict[str, Any]] = {}
_loaded = False


def split_cache_model(model: str) -> tuple[str, bool]:
    raw = (model or "").strip()
    if raw.endswith(CACHE_SUFFIX) and len(raw) > len(CACHE_SUFFIX):
        return raw[: -len(CACHE_SUFFIX)], True
    return raw, False


def normalize_model(model: str) -> str:
    """剥除 流式扛截断- / 抗截断- / -缓存，还原基础模型名。"""
    from aistudio_api.application.model_alias import split_model_alias
    from aistudio_api.application.reply_tool import split_segmented_model

    base, _ = split_cache_model(model)
    base, _ = split_segmented_model(base)
    base, _ = split_model_alias(base)
    return base


def enabled() -> bool:
    raw = os.getenv("AISTUDIO_RESPONSE_CACHE")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def ttl_seconds() -> int:
    raw = os.getenv("AISTUDIO_RESPONSE_CACHE_TTL")
    if raw is None or not raw.strip():
        return 1800
    try:
        return max(0, int(raw.strip()))
    except ValueError:
        return 1800


def storage_path() -> Path:
    raw = (os.getenv("AISTUDIO_RESPONSE_CACHE_FILE") or "").strip()
    if raw:
        return Path(raw)
    return resolve_data_dir() / "response_cache.json"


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
        atomic_write_json(storage_path(), _cache, compact=True)
        _prune_bodies(_cache)
    except Exception as exc:  # noqa: BLE001
        logger.warning("保存响应缓存失败 (%s): %s", storage_path(), exc)


def load() -> int:
    """启动时恢复。arm 状态保留（受 TTL 约束）。"""
    global _cache, _loaded
    with _lock:
        if _loaded:
            return len(_cache)
        _loaded = True
    if not enabled():
        return 0
    path = storage_path()
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取响应缓存失败 (%s): %s", path, exc)
        return 0
    if isinstance(data, dict):
        with _lock:
            for model, item in data.items():
                if isinstance(item, dict) and item.get("body") and "|" in model:
                    _cache[model] = item
    logger.info("已加载响应缓存: path=%s, 模型数=%d", path, len(_cache))
    return len(_cache)


def save(
    model: str,
    text: str,
    *,
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
    entry_id: int | None = None,
) -> None:
    """记录某模型最近一次成功响应的正文。"""
    if not enabled() or not text:
        return
    key = _key(model)
    with _lock:
        prev = _cache.get(key) or {}
        _cache[key] = {
            **_store_body(key, text),
            "finish_reason": finish_reason or prev.get("finish_reason"),
            "usage": usage or prev.get("usage"),
            "entry_id": entry_id if entry_id is not None else prev.get("entry_id"),
            "saved_at": time.time(),
            # 覆盖缓存时保留已有的 arm（用户可能先 arm 再被新响应刷新）
            "armed_at": prev.get("armed_at"),
        }
        _persist()


def arm(model: str, entry_id: int | None = None) -> dict[str, Any] | None:
    """把该模型的缓存标记为「下一次请求直接返回」。

    ``entry_id`` 不为空时，用该记录对应的缓存（仅当它就是这个模型的最新一条）。
    """
    key = _key(model)
    with _lock:
        item = _cache.get(key)
        if not item:
            return None
        if entry_id is not None and item.get("entry_id") not in (None, entry_id):
            # 请求的不是最新那条，拒绝（避免误用旧内容）
            return None
        item["armed_at"] = time.time()
        _persist()
        return _read_body(item)


def disarm(model: str) -> bool:
    key = _key(model)
    with _lock:
        item = _cache.get(key)
        if not item:
            return False
        item["armed_at"] = None
        _persist()
        return True


def clear(model: str | None = None) -> None:
    with _lock:
        if model:
            _cache.pop(_key(model), None)
        else:
            _cache.clear()
        _persist()


def _armed(item: dict[str, Any]) -> bool:
    armed_at = item.get("armed_at")
    if not armed_at:
        return False
    ttl = ttl_seconds()
    if ttl and time.time() - float(armed_at) > ttl:
        return False
    return True


def peek(model: str) -> dict[str, Any] | None:
    """查看该模型的缓存（不消费 arm）。"""
    key = _key(model)
    with _lock:
        item = _cache.get(key)
        if not item and _scope.get():
            item = _cache.get("|" + (model or "-"))
        if not item:
            return None
        out = _read_body(item)
        if out is None:
            return None
        out["armed"] = _armed(item)
        return out


def take(model: str) -> dict[str, Any] | None:
    """若已 arm 且未过期，返回缓存内容并**解除 arm**（一次性）。"""
    if not enabled():
        return None
    key = _key(model)
    with _lock:
        item = _cache.get(key)
        if not item and _scope.get():
            item = _cache.get("|" + (model or "-"))
        if not item or not _armed(item):
            return None
        item["armed_at"] = None
        _persist()
        out = _read_body(item)
        if out is None:
            return None
        out["armed"] = False
        return out


def snapshot() -> list[dict[str, Any]]:
    """给前端用的列表：每个模型一条。"""
    with _lock:
        items = []
        for model, item in _cache.items():
            scope, _, model = model.partition("|")
            if scope != _scope.get():
                continue
            items.append(
                {
                    "model": model,
                    "chars": item["chars"],
                    "entry_id": item.get("entry_id"),
                    "saved_at": item.get("saved_at"),
                    "armed": _armed(item),
                    "preview": item["preview"],
                }
            )
    items.sort(key=lambda x: x.get("saved_at") or 0, reverse=True)
    return items


# ---------------------------------------------------------------- 文本提取


def _text_from_gemini_obj(obj: dict[str, Any]) -> tuple[str, str | None]:
    out: list[str] = []
    finish = None
    cands = obj.get("candidates")
    if isinstance(cands, list) and cands and isinstance(cands[0], dict):
        cand = cands[0]
        reason = cand.get("finishReason")
        if isinstance(reason, str):
            finish = reason
        content = cand.get("content")
        if isinstance(content, dict):
            for part in content.get("parts") or []:
                if not isinstance(part, dict) or part.get("thought"):
                    continue
                txt = part.get("text")
                if isinstance(txt, str):
                    out.append(txt)
    return "".join(out), finish


def _text_from_openai_obj(obj: dict[str, Any]) -> tuple[str, str | None]:
    finish = None
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", None
    choice = choices[0]
    if not isinstance(choice, dict):
        return "", None
    reason = choice.get("finish_reason")
    if isinstance(reason, str):
        finish = reason
    for holder in (choice.get("delta"), choice.get("message")):
        if isinstance(holder, dict):
            content = holder.get("content")
            if isinstance(content, str):
                return content, finish
    return "", finish


def build_gemini_payload(
    text: str, finish: str | None, usage: dict[str, Any] | None
) -> dict[str, Any]:
    """把缓存内容包装成标准 Gemini 响应字典。"""
    payload: dict[str, Any] = {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": text}]},
                "finishReason": finish or "STOP",
                "index": 0,
            }
        ]
    }
    if usage:
        payload["usageMetadata"] = usage
    return payload


def extract_text(raw: str) -> tuple[str, str | None]:
    """从响应原文里提取「助手正文」和 finishReason。

    同时兼容：
      - 非流式 JSON（Gemini ``candidates`` / OpenAI ``choices.message``）
      - SSE 流（逐帧累加 ``parts.text`` / ``delta.content``）
    """
    if not raw:
        return "", None

    stripped = raw.strip()
    # 先按整体 JSON 试
    if stripped.startswith("{") and '"data:' not in stripped[:20]:
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                if "candidates" in obj:
                    return _text_from_gemini_obj(obj)
                if "choices" in obj:
                    return _text_from_openai_obj(obj)
        except ValueError:
            pass

    # 按 SSE 逐帧解析
    texts: list[str] = []
    finish: str | None = None
    for line in stripped.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(obj, dict) or "error" in obj:
            continue
        if "candidates" in obj:
            t, f = _text_from_gemini_obj(obj)
        elif "choices" in obj:
            t, f = _text_from_openai_obj(obj)
        else:
            continue
        if t:
            texts.append(t)
        if f:
            finish = f
    return "".join(texts), finish
