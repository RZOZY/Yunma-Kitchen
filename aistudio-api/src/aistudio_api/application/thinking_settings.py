"""按模型区分的思考强度（thinking level）默认值。

Gemini 的 ``thinkingConfig.thinkingLevel`` 控制模型回答前「想多久」：

- ``off``     —— 不思考（发 thinkingBudget=0；注意部分模型仍会有少量思考）
- ``minimal`` —— 最小
- ``low``     —— 低（原始默认）
- ``medium``  —— 中
- ``high``    —— 高

**按模型配置**：每个模型可以单独指定档位，没指定的走 ``default``。
只在客户端自己没有传 ``reasoningEffort`` / ``thinkingConfig`` 时生效。

存储：``data/thinking_config.json``

```json
{
  "default": "low",
  "models": {
    "gemini-4-hydrogen": "off",
    "gemini-3.5-flash-lite": "low"
  }
}
```
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from aistudio_api.application.gggateway_catalog import canonical_upstream_model
from aistudio_api.config import resolve_data_dir
from aistudio_api.infrastructure.utils.common import atomic_write_json
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("thinking")

LEVELS: tuple[str, ...] = ("off", "minimal", "low", "medium", "high", "xhigh")
DEFAULT_LEVEL = "low"

_lock = threading.Lock()
_cache: dict[str, Any] | None = None


def _storage_path() -> Path:
    return resolve_data_dir() / "thinking_config.json"


def _normalize_level(raw: object, fallback: str = DEFAULT_LEVEL) -> str:
    value = str(raw or "").strip().lower()
    return value if value in LEVELS else fallback


def load() -> dict[str, Any]:
    global _cache
    with _lock:
        if _cache is not None:
            return {"default": _cache["default"], "models": dict(_cache["models"]), "levels": list(LEVELS)}
    path = _storage_path()
    default_level = DEFAULT_LEVEL
    models: dict[str, str] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            default_level = _normalize_level(data.get("default"), DEFAULT_LEVEL)
            raw_models = data.get("models")
            if isinstance(raw_models, dict):
                for name, lv in raw_models.items():
                    key = _normalize_model_name(name)
                    if not key:
                        continue
                    norm = str(lv or "").strip().lower()
                    if norm in LEVELS:
                        models[key] = norm
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取思考强度配置失败，用默认 %s: %s", DEFAULT_LEVEL, exc)
    cfg = {"default": default_level, "models": models}
    with _lock:
        _cache = cfg
    return {"default": default_level, "models": dict(models), "levels": list(LEVELS)}


def save(cfg: dict[str, Any]) -> dict[str, Any]:
    global _cache
    default_level = _normalize_level(cfg.get("default"), DEFAULT_LEVEL)
    models: dict[str, str] = {}
    raw_models = cfg.get("models")
    if isinstance(raw_models, dict):
        for name, lv in raw_models.items():
            key = _normalize_model_name(name)
            if not key:
                continue
            norm = str(lv or "").strip().lower()
            if norm in LEVELS:
                models[key] = norm
    payload = {"default": default_level, "models": models}

    path = _storage_path()
    try:
        atomic_write_json(path, payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("保存思考强度配置失败: %s", exc)
    with _lock:
        _cache = payload
    logger.info(
        "思考强度已更新: default=%s, 单独指定的模型 %d 个", default_level, len(models)
    )
    return {"default": default_level, "models": dict(models), "levels": list(LEVELS)}


def _normalize_model_name(model: str | None) -> str:
    if not model:
        return ""
    name = str(model).strip()
    # 剥掉 抗截断-/续写- 等别名前缀（虽然路由层已剥过一次，这里兜底）
    try:
        from aistudio_api.application.model_alias import split_model_alias

        name = split_model_alias(name)[0]
    except Exception:  # noqa: BLE001
        pass
    return canonical_upstream_model(name)


def level_for(model: str | None) -> str:
    """取该模型生效的思考强度（``off`` 表示发 budget=0）。"""
    cfg = load()
    key = _normalize_model_name(model)
    if key:
        models = cfg["models"]
        if key in models:
            return models[key]
        # 容忍 "gemini-4-hydrogen-001" 这类后缀变体
        for name, lv in models.items():
            if key.startswith(name) or name.startswith(key):
                return lv
    return cfg["default"]


def default_level() -> str:
    """全局默认档位（兼容旧调用）。"""
    return load()["default"]


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None
