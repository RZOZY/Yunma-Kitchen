"""Models and metadata routes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException

from aistudio_api.api.dependencies import get_runtime_state
from aistudio_api.api.response_models import (
    GeminiModelListResponse,
    GeminiModelResponse,
)
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("routes.models")

if TYPE_CHECKING:
    from aistudio_api.api.state import RuntimeState
router = APIRouter()


def _to_gemini_model(model_data: Mapping[str, object]) -> GeminiModelResponse:
    raw_id = str(model_data.get("id") or model_data.get("name") or "")
    clean_id = raw_id.removeprefix("models/")
    name = f"models/{clean_id}"
    version = str(model_data.get("version") or "001")
    display_name = str(model_data.get("displayName") or clean_id)
    description = str(model_data.get("description") or f"Google {display_name} model")
    input_tokens = int(str(model_data.get("inputTokenLimit") or 1048576))
    output_tokens = int(str(model_data.get("outputTokenLimit") or 8192))
    raw_methods = model_data.get("supportedGenerationMethods")
    methods = (
        [str(x) for x in raw_methods]
        if isinstance(raw_methods, list) and raw_methods
        else [
            "generateContent",
            "countTokens",
            "createCachedContent",
        ]
    )
    raw_temp = model_data.get("temperature")
    temperature = (
        float(raw_temp)
        if isinstance(raw_temp, (int, float)) and not isinstance(raw_temp, bool)
        else 1.0
    )
    raw_top_p = model_data.get("topP")
    top_p = (
        float(raw_top_p)
        if isinstance(raw_top_p, (int, float)) and not isinstance(raw_top_p, bool)
        else 0.95
    )
    raw_top_k = model_data.get("topK")
    top_k = (
        int(raw_top_k)
        if isinstance(raw_top_k, (int, float)) and not isinstance(raw_top_k, bool)
        else 64
    )
    return GeminiModelResponse(
        name=name,
        version=version,
        displayName=display_name,
        description=description,
        inputTokenLimit=input_tokens,
        outputTokenLimit=output_tokens,
        supportedGenerationMethods=methods,
        temperature=temperature,
        topP=top_p,
        topK=top_k,
    )


@router.get("/v1beta/models", response_model=GeminiModelListResponse)
async def list_models(
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> GeminiModelListResponse:
    session = runtime_state.client.session if runtime_state.client else None
    from aistudio_api.application.gggateway_catalog import (
        GGGATEWAY_BASE_MODELS,
        canonical_upstream_model,
        effective_thinking_levels,
        is_chat_catalog_entry,
    )
    from aistudio_api.application.model_alias import aliases_for
    from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

    discovered = await model_discovery.get_models(session=session)
    catalog_entries: list[tuple[str, Mapping[str, object]]] = []
    seen_upstreams: set[str] = set()

    for item in discovered:
        if not is_chat_catalog_entry(item):
            continue
        raw_id = str(item.get("id") or item.get("name") or "").removeprefix("models/")
        up = canonical_upstream_model(raw_id)
        if not up or up in seen_upstreams:
            continue
        seen_upstreams.add(up)
        catalog_entries.append((up, item))

    # Ensure all 10 GGGateway built-in base models are always present
    for spec in GGGATEWAY_BASE_MODELS:
        if spec.upstream_model not in seen_upstreams:
            seen_upstreams.add(spec.upstream_model)
            catalog_entries.append(
                (
                    spec.upstream_model,
                    {
                        "id": spec.upstream_model,
                        "displayName": spec.display_title,
                        "description": f"Google {spec.upstream_model} model",
                    },
                )
            )

    expanded: list[GeminiModelResponse] = []
    for upstream_id, raw_info in catalog_entries:
        base_resp = _to_gemini_model(raw_info)
        pg_base = f"pg-{upstream_id}"
        t_levels = effective_thinking_levels(upstream_id, raw_info)
        variants: list[tuple[str, str]] = [(pg_base, base_resp.displayName)]
        for lv in t_levels:
            variants.append((f"{pg_base}-{lv.lower()}", f"{base_resp.displayName} ({lv})"))

        for var_id, var_title in variants:
            for alias, mode in aliases_for(var_id):
                if mode == "transport_tool":
                    expanded.append(
                        base_resp.model_copy(
                            update={
                                "name": f"models/{alias}",
                                "displayName": f"抗截断-{var_title}",
                                "description": f"[工具包裹] {base_resp.description}",
                            }
                        )
                    )
                else:
                    expanded.append(
                        base_resp.model_copy(
                            update={
                                "name": f"models/{alias}",
                                "displayName": var_title,
                            }
                        )
                    )

    logger.debug("返回 GGGateway 标准化模型目录: count=%d", len(expanded))
    return GeminiModelListResponse(models=expanded)


@router.get("/v1beta/models/{model_id:path}", response_model=GeminiModelResponse)
async def get_model(
    model_id: str,
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> GeminiModelResponse:
    session = runtime_state.client.session if runtime_state.client else None
    from aistudio_api.application.gggateway_catalog import canonical_upstream_model
    from aistudio_api.application.model_alias import split_model_alias
    from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

    real_id, _ = split_model_alias(model_id)
    upstream_id = canonical_upstream_model(real_id)
    model_info = await model_discovery.get_model_by_id(upstream_id, session=session)
    if model_info is not None:
        logger.debug("返回模型详情: model=%s -> %s", model_id, upstream_id)
        return _to_gemini_model(model_info).model_copy(
            update={"name": f"models/{model_id.removeprefix('models/')}"}
        )
    logger.warning("模型不存在: model=%s", model_id)
    raise HTTPException(status_code=404, detail="Model not found")
