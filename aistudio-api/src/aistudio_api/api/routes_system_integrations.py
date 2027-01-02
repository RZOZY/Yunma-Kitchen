"""Protected API key and independent upstream management routes."""

from __future__ import annotations

import time

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from aistudio_api.infrastructure.gateway.model_defaults import _resolve_config_path, invalidate_config_cache
from aistudio_api.infrastructure.utils.common import atomic_write_text
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("routes.system")
router = APIRouter()


class ApiKeyItemModel(BaseModel):
    name: str = "API Key"
    key: str = ""
    created_at: str | None = None
    allow_web_search: bool = True


class CreateApiKeyRequest(BaseModel):
    name: str = "API Key"
    key: str | None = None


class UpdateApiKeyRequest(BaseModel):
    name: str


class DeleteApiKeyBodyRequest(BaseModel):
    key: str


class RenameApiKeyBodyRequest(BaseModel):
    key: str
    name: str


@router.get("/api-keys", response_model=list[ApiKeyItemModel])
async def list_api_keys() -> list[ApiKeyItemModel]:
    """获取 config.yaml 中配置的 API Keys 列表。"""
    from aistudio_api.application import search_settings
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_configured_api_key_items,
    )

    items = get_configured_api_key_items()
    return [
        ApiKeyItemModel(
            name=item.get("name") or "API Key",
            key=item.get("key") or "",
            created_at=item.get("created_at") or None,
            allow_web_search=search_settings.get_key_web_search(item.get("key") or ""),
        )
        for item in items
    ]


@router.post("/api-keys", response_model=ApiKeyItemModel)
async def create_api_key(req: CreateApiKeyRequest) -> ApiKeyItemModel:
    """在 config.yaml 中添加新的 API Key。"""
    import secrets
    from datetime import UTC, datetime

    new_key = (
        req.key.strip()
        if req.key and req.key.strip()
        else f"sk-aistudio-{secrets.token_hex(16)}"
    )
    created_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    name = req.name.strip() if req.name.strip() else "API Key"

    config_path = _resolve_config_path(None)
    content = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    parsed = yaml.safe_load(content) or {}
    if not isinstance(parsed, dict):
        parsed = {}

    raw_keys = parsed.get("api_keys")
    new_list: list[dict[str, str]] = []
    if isinstance(raw_keys, list):
        for item in raw_keys:
            if isinstance(item, dict):
                new_list.append(
                    {
                        "name": str(item.get("name") or "API Key"),
                        "key": str(item.get("key") or ""),
                        "created_at": str(item.get("created_at") or ""),
                    }
                )
            elif isinstance(item, str) and item.strip():
                new_list.append(
                    {"name": "API Key", "key": item.strip(), "created_at": ""}
                )

    new_list.append({"name": name, "key": new_key, "created_at": created_at})
    parsed["api_keys"] = new_list

    atomic_write_text(
        config_path,
        yaml.dump(parsed, allow_unicode=True, sort_keys=False),
        mode=0o600,
    )
    invalidate_config_cache()

    logger.info("创建 API Key: 备注=%s, 前缀=%s", name, new_key[:8] + "...")
    return ApiKeyItemModel(name=name, key=new_key, created_at=created_at)


def _delete_api_key_value(key_value: str) -> dict[str, bool]:
    config_path = _resolve_config_path(None)
    content = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    parsed = yaml.safe_load(content) or {}
    if not isinstance(parsed, dict):
        raise HTTPException(404, detail="未找到 API Key")

    raw_keys = parsed.get("api_keys")
    new_list: list[dict[str, str]] = []
    found = False
    if isinstance(raw_keys, list):
        for item in raw_keys:
            item_key = str(item.get("key") if isinstance(item, dict) else item).strip()
            if item_key == key_value:
                found = True
                continue
            if isinstance(item, dict):
                new_list.append(
                    {
                        "name": str(item.get("name") or "API Key"),
                        "key": item_key,
                        "created_at": str(item.get("created_at") or ""),
                    }
                )
            elif item_key:
                new_list.append({"name": "API Key", "key": item_key, "created_at": ""})

    if not found:
        raise HTTPException(404, detail="未找到该 API Key")

    parsed["api_keys"] = new_list
    atomic_write_text(
        config_path,
        yaml.dump(parsed, allow_unicode=True, sort_keys=False),
        mode=0o600,
    )
    invalidate_config_cache()

    logger.info("删除 API Key: 前缀=%s", key_value[:8] + "...")
    return {"ok": True}


def _rename_api_key_value(key_value: str, raw_name: str) -> ApiKeyItemModel:
    config_path = _resolve_config_path(None)
    content = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    parsed = yaml.safe_load(content) or {}
    if not isinstance(parsed, dict):
        raise HTTPException(404, detail="未找到 API Key")

    raw_keys = parsed.get("api_keys")
    new_list: list[dict[str, str]] = []
    updated_item: ApiKeyItemModel | None = None
    new_name = raw_name.strip() if raw_name.strip() else "API Key"

    if isinstance(raw_keys, list):
        for item in raw_keys:
            item_key = str(item.get("key") if isinstance(item, dict) else item).strip()
            created = str(item.get("created_at") if isinstance(item, dict) else "")
            if item_key == key_value:
                updated_item = ApiKeyItemModel(
                    name=new_name, key=item_key, created_at=created or None
                )
                new_list.append(
                    {"name": new_name, "key": item_key, "created_at": created}
                )
            else:
                name_val = str(
                    item.get("name") if isinstance(item, dict) else "API Key"
                )
                new_list.append(
                    {"name": name_val, "key": item_key, "created_at": created}
                )

    if not updated_item:
        raise HTTPException(404, detail="未找到该 API Key")

    parsed["api_keys"] = new_list
    atomic_write_text(
        config_path,
        yaml.dump(parsed, allow_unicode=True, sort_keys=False),
        mode=0o600,
    )
    invalidate_config_cache()
    logger.info("更新 API Key 备注: 前缀=%s, 备注=%s", key_value[:8] + "...", new_name)
    return updated_item


@router.post("/api-keys/delete")
async def delete_api_key_by_body(req: DeleteApiKeyBodyRequest) -> dict[str, bool]:
    """在 config.yaml 中删除指定 API Key（密钥经请求体传递，避免进入 URL 日志）。"""
    return _delete_api_key_value(req.key.strip())


class ToggleApiKeySearchRequest(BaseModel):
    key: str
    allow_web_search: bool | None = None


@router.post("/api-keys/toggle-search")
async def toggle_api_key_search(req: ToggleApiKeySearchRequest) -> dict[str, object]:
    """切换单个 API Key 的联网搜索权限。"""
    from aistudio_api.application import search_settings

    val = search_settings.set_key_web_search(req.key, req.allow_web_search)
    return {"ok": True, "allow_web_search": val}


@router.put("/api-keys/rename", response_model=ApiKeyItemModel)
async def update_api_key_name_by_body(
    req: RenameApiKeyBodyRequest,
) -> ApiKeyItemModel:
    """在 config.yaml 中更新指定 API Key 的备注名（密钥经请求体传递）。"""
    return _rename_api_key_value(req.key.strip(), req.name)


@router.delete("/api-keys/{key_value:path}")
async def delete_api_key(key_value: str) -> dict[str, bool]:
    """在 config.yaml 中删除指定 API Key。"""
    return _delete_api_key_value(key_value)


@router.put("/api-keys/{key_value:path}", response_model=ApiKeyItemModel)
async def update_api_key_name(
    key_value: str, req: UpdateApiKeyRequest
) -> ApiKeyItemModel:
    """在 config.yaml 中更新指定 API Key 的备注名。"""
    return _rename_api_key_value(key_value, req.name)


class MoonUpstreamUpdateRequest(BaseModel):
    enabled: bool | None = None
    base_url: str | None = None
    api_key: str | None = None
    prefix: str | None = None
    max_concurrency: int | None = None


@router.get("/api/moon-upstream")
async def get_moon_upstream():
    """读取独立上游（moon）配置、并发统计与模型列表。"""
    from aistudio_api.application import moon_upstream

    return moon_upstream.get_ui_state()


@router.put("/api/moon-upstream")
async def update_moon_upstream(req: MoonUpstreamUpdateRequest):
    """更新独立上游配置并持久化。"""
    from aistudio_api.application import moon_upstream

    moon_upstream.save_config(req.model_dump(exclude_none=True))
    return moon_upstream.get_ui_state()


class IndependentUpstreamCreateRequest(BaseModel):
    name: str | None = None
    enabled: bool = True
    base_url: str
    api_key: str = ""
    prefix: str
    max_concurrency: int = 1


class IndependentUpstreamUpdateRequest(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    base_url: str | None = None
    api_key: str | None = None
    prefix: str | None = None
    max_concurrency: int | None = None


@router.get("/api/upstreams")
async def list_independent_upstreams():
    """列出全部独立上游配置、并发统计与模型。"""
    from aistudio_api.application import moon_upstream

    return {"upstreams": moon_upstream.list_ui_upstreams()}


@router.post("/api/upstreams")
async def create_independent_upstream(req: IndependentUpstreamCreateRequest):
    """新增一个独立上游。"""
    from aistudio_api.application import moon_upstream

    try:
        item = moon_upstream.create_upstream(req.model_dump())
        return {"upstream": item, "upstreams": moon_upstream.list_ui_upstreams()}
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


@router.put("/api/upstreams/{upstream_id}")
async def update_independent_upstream(
    upstream_id: str, req: IndependentUpstreamUpdateRequest
):
    """更新指定独立上游配置。"""
    from aistudio_api.application import moon_upstream

    try:
        item = moon_upstream.update_upstream(
            upstream_id, req.model_dump(exclude_none=True)
        )
        return {"upstream": item, "upstreams": moon_upstream.list_ui_upstreams()}
    except KeyError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from exc


@router.delete("/api/upstreams/{upstream_id}")
async def delete_independent_upstream(upstream_id: str):
    """删除指定独立上游。"""
    from aistudio_api.application import moon_upstream

    try:
        moon_upstream.delete_upstream(upstream_id)
        return {"ok": True, "upstreams": moon_upstream.list_ui_upstreams()}
    except KeyError as exc:
        raise HTTPException(404, detail=str(exc)) from exc


@router.post("/api/upstreams/{upstream_id}/refresh")
async def refresh_independent_upstream(upstream_id: str):
    """重新拉取指定独立上游的模型列表。"""
    from aistudio_api.application import moon_upstream

    try:
        return await moon_upstream.refresh_upstream(upstream_id)
    except KeyError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": str(exc),
            "upstreams": moon_upstream.list_ui_upstreams(),
        }


@router.post("/api/moon-upstream/refresh")
async def refresh_moon_upstream_models():
    """立即从独立上游拉取最新模型列表。"""
    from aistudio_api.application import moon_upstream

    t0 = time.monotonic()
    try:
        models = await moon_upstream.fetch_prefixed_models(force=True)
        return {
            "ok": True,
            "count": len(models),
            "models": models,
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "state": moon_upstream.get_ui_state(),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": str(exc),
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "state": moon_upstream.get_ui_state(),
        }
