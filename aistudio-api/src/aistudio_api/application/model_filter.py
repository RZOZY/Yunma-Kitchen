"""OpenAI 兼容接口的模型白名单。

用户可以在后台页面上勾选「哪些模型允许出现在 ``/v1/models`` 里」，
不勾选的模型客户端就看不到（减少下拉框噪音，避免误选贵的模型）。

存储：``data/model_filter.json``

```json
{
  "mode": "versions",            // versions | explicit | all
  "versions": ["3.6", "3.8", "4"],
  "models": []
}
```

- ``versions``  —— 按版本号前缀过滤（默认）
- ``explicit``  —— 只允许 ``models`` 里列出的真实模型名
- ``all``       —— 不做过滤

环境变量 ``AISTUDIO_OPENAI_MODEL_VERSIONS`` 只在**没有存过配置**时作为初始默认；
一旦在页面上保存过，以文件为准（``all`` 或空字符串表示放开）。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from aistudio_api.application.gggateway_catalog import APPROVED_UPSTREAM_MODELS, RETIRED_MODEL, canonical_upstream_model
from aistudio_api.config import resolve_data_dir
from aistudio_api.infrastructure.utils.common import atomic_write_json
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("model_filter")

DEFAULT_VERSIONS = ("4", "helium")
_PREVIOUS_CATALOG = {"gemini-4-carbon", "gemini-4-neon", RETIRED_MODEL}
_LEGACY_8_SET = frozenset(
    {
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.1-pro-preview",
        "gemini-3.8-flash",
        "gemini-4-carbon",
        "gemini-4-helium",
        "gemini-4-hydrogen",
        "gemini-4-neon",
    }
)
DEFAULT_WHITELIST_MODELS = tuple(sorted(APPROVED_UPSTREAM_MODELS))
_lock = threading.Lock()
_cache: dict[str, Any] | None = None


def _storage_path() -> Path:
    return resolve_data_dir() / "model_filter.json"


def _default_config() -> dict[str, Any]:
    raw = os.getenv("AISTUDIO_OPENAI_MODEL_VERSIONS")
    if raw is None or not raw.strip():
        return {
            "mode": "gggateway",
            "versions": list(DEFAULT_VERSIONS),
            "models": list(DEFAULT_WHITELIST_MODELS),
        }
    text = raw.strip()
    if text.lower() in {"gggateway", "pg"}:
        return {"mode": "gggateway", "versions": list(DEFAULT_VERSIONS), "models": list(DEFAULT_WHITELIST_MODELS)}
    if text.lower() in {"all", "*", "any"}:
        return {"mode": "all", "versions": [], "models": []}
    versions = [v.strip() for v in text.split(",") if v.strip()]
    return {"mode": "versions", "versions": versions, "models": []}


def load() -> dict[str, Any]:
    """读配置（带内存缓存，自动升级旧版 8 模型写死列表为 GGGateway 动态对话目录模式）。"""
    global _cache
    with _lock:
        if _cache is not None:
            return dict(_cache)
    path = _storage_path()
    cfg: dict[str, Any]
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            loaded_mode = str(data.get("mode") or "gggateway").lower()
            loaded_models = [str(m) for m in (data.get("models") or [])]
            if loaded_mode == "explicit" and (
                {m.lower() for m in loaded_models} == _LEGACY_8_SET
                or {canonical_upstream_model(m) for m in loaded_models} == _PREVIOUS_CATALOG
            ):
                cfg = _default_config()
            else:
                cfg = {
                    "mode": loaded_mode,
                    "versions": [str(v) for v in (data.get("versions") or [])],
                    "models": loaded_models,
                }
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取模型过滤配置失败，用默认值: %s", exc)
            cfg = _default_config()
    else:
        cfg = _default_config()
    with _lock:
        _cache = cfg
    return dict(cfg)


def save(cfg: dict[str, Any]) -> dict[str, Any]:
    """保存配置。非法值会被规整。"""
    global _cache
    mode = str(cfg.get("mode") or "gggateway").lower()
    if mode not in {"gggateway", "versions", "explicit", "all"}:
        mode = "gggateway"
    normalized = {
        "mode": mode,
        "versions": sorted({str(v).strip() for v in (cfg.get("versions") or []) if str(v).strip()}),
        "models": sorted({str(m).strip() for m in (cfg.get("models") or []) if str(m).strip()}),
    }
    path = _storage_path()
    try:
        atomic_write_json(path, normalized)
    except Exception as exc:  # noqa: BLE001
        logger.warning("保存模型过滤配置失败: %s", exc)
    with _lock:
        _cache = normalized
    logger.info(
        "模型过滤已更新: mode=%s versions=%s explicit=%d",
        normalized["mode"],
        normalized["versions"],
        len(normalized["models"]),
    )
    return dict(normalized)


def is_allowed(base_model: str) -> bool:
    """``base_model`` 是去掉抗截断前缀后的模型名（支持 pg- 与思考后缀）。"""
    from aistudio_api.application.gggateway_catalog import (
        is_excluded_upstream_model,
    )

    cfg = load()
    mode = cfg["mode"]
    name = canonical_upstream_model(base_model)
    if is_excluded_upstream_model(name):
        return False
    if mode in {"gggateway", "all"}:
        return True
    if mode == "explicit":
        allowed_set = {canonical_upstream_model(m) for m in cfg["models"]}
        return name in allowed_set
    for ver in cfg["versions"]:
        v = ver.lower()
        if v == "4" and name == "gemini-helium":
            return True
        if f"-{v}-" in name or f"-{v}." in name or name.endswith(f"-{v}"):
            return True
    return False


def invalidate() -> None:
    """清掉内存缓存（配置文件被外部修改时用）。"""
    global _cache
    with _lock:
        _cache = None
