"""动态模型发现与元数据获取服务。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aistudio_api.infrastructure.gateway.session import GatewaySession

from aistudio_api.application.gggateway_catalog import (
    BASE_SPEC_BY_UPSTREAM, RETIRED_MODEL, built_in_quota_cap, canonical_upstream_model,
    fallback_thinking_levels, is_chat_catalog_entry,
)
from aistudio_api.infrastructure.account.cookie_parser import (
    build_makersuite_headers,
    get_cookie_id_from_meta,
    load_cookies_from_auth_file,
)
from aistudio_api.infrastructure.gateway.egress_gate import egress_blocked, require_egress
from aistudio_api.infrastructure.gateway.transport import _sync_response_cookies
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("model_discovery")


# ListModels field 65 (index 64) 主能力码语义映射
MODEL_CAPABILITY_NAMES: dict[int, str] = {
    1: "chat_model",
    9: "code_execution",
    10: "function_declarations",
    12: "google_search",
    13: "url_context",
    20: "video_route",
    21: "image_route",
    25: "thinking",
    26: "live_route",
    35: "thinking_budget",
    37: "speech_route",
    43: "media_resolution",
    46: "speech_translation",
    47: "aspect_ratio",
    48: "code_assistant",
    49: "output_resolution",
    52: "thinking_level",
    53: "music_route",
    54: "image_search",
    58: "google_maps",
    59: "interaction_route",
    67: "tts_voices",
    85: "speech_metadata",
    91: "output_continuation",
}


def _extract_int_list(raw: object) -> list[int]:
    if not isinstance(raw, list):
        return []
    res: list[int] = []
    for item in raw:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            res.append(item)
        elif isinstance(item, float) and item.is_integer():
            res.append(int(item))
    return res


def _extract_model_aliases(raw: object) -> list[str]:
    if not isinstance(raw, list) or not raw:
        return []
    if isinstance(raw[0], str):
        return [
            s.removeprefix("models/") for s in raw if isinstance(s, str) and s.strip()
        ]
    aliases: list[str] = []
    for item in raw:
        if (
            isinstance(item, list)
            and item
            and isinstance(item[0], str)
            and item[0].strip()
        ):
            aliases.append(item[0].removeprefix("models/"))
    return aliases


# 本地保底默认模型列表（100% 对齐最新 GGGateway 三款旗舰基座）
_FALLBACK_MODELS = [
    {
        "id": "gemini-4-carbon",
        "displayName": "Gemini 4 Carbon",
        "description": "Google Gemini 4 Carbon flagship reasoning model (Ultra)",
        "accessModes": [4],
        "paid": True,
        "capabilityCodes": [1, 10, 12, 25, 52, 91],
        "thinkingLevels": [1, 2, 3],
    },
    {
        "id": "gemini-4-neon",
        "displayName": "Gemini 4 Neon",
        "description": "Google Gemini 4 Neon advanced reasoning model (Pro+)",
        "accessModes": [3],
        "paid": True,
        "capabilityCodes": [1, 10, 12, 25, 52, 91],
        "thinkingLevels": [1, 2, 3, 5],
    },
    {
        "id": "gemini-helium",
        "displayName": "Gemini Helium",
        "description": "Google Gemini Helium",
        "aliases": ["gemini-4-helium", "4he"],
        "paid": False,
        "inputTokenLimit": 1048576,
        "outputTokenLimit": 65536,
        "capabilityCodes": [1, 10, 12, 25, 52],
        "thinkingLevels": [4, 1, 2, 3, 5],
        "thinkingLevelNames": fallback_thinking_levels("gemini-helium"),
    },
]


class ModelDiscoveryService:
    """动态获取 Google AI Studio 支持的模型列表（带缓存与保底）。"""

    def __init__(self, cache_ttl_seconds: int = 600) -> None:
        self._cache_ttl = cache_ttl_seconds
        self._cached_models: list[dict[str, object]] = []
        self._last_fetched_at: float = 0.0
        self._quota_family_map: dict[str, str] = {}
        self._quota_family_members: dict[str, list[str]] = {}
        self._lock = asyncio.Lock()
        self._refresh_task: asyncio.Task[None] | None = None
        self._retry_at = 0.0

    def hot_models(self, session: GatewaySession | None = None) -> dict[str, dict[str, object]]:
        """Read the last complete catalog. Never join the discovery lock or an RPC."""
        stale = not self._cached_models or time.time() - self._last_fetched_at >= self._cache_ttl
        if stale and time.monotonic() >= self._retry_at and not egress_blocked():
            if self._refresh_task is None or self._refresh_task.done():
                self._refresh_task = asyncio.create_task(self._refresh(session), name="refresh-models")

        # Preserve catalog order and fill gaps in tier-specific ListModels responses.
        result = {str(row["id"]): dict(row) for row in _FALLBACK_MODELS}
        for row in self._cached_models:
            model = canonical_upstream_model(str(row.get("id") or row.get("name") or ""))
            if model in result and is_chat_catalog_entry(row):
                result[model].update(row, id=model)
        helium = result["gemini-helium"]
        helium.update(inputTokenLimit=1048576, outputTokenLimit=65536,
                      thinkingLevelNames=fallback_thinking_levels("gemini-helium"))
        return result

    async def _refresh(self, session: GatewaySession | None) -> None:
        try:
            await self.get_models(session=session)
        except Exception:
            logger.exception("后台模型目录刷新失败")
        finally:
            # Back off after a failed refresh while continuing to serve the last snapshot.
            self._retry_at = time.monotonic() + min(30, self._cache_ttl)

    async def stop_refresh(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_task.cancel()
            await asyncio.gather(self._refresh_task, return_exceptions=True)

    async def get_models(
        self,
        *,
        force_refresh: bool = False,
        cookies: dict[str, str] | None = None,
        auth_user: str = "0",
        auth_file: str | None = None,
        expected_cookie_id: str | None = None,
        session: GatewaySession | None = None,
    ) -> list[dict[str, object]]:
        """获取可用模型列表。"""
        now = time.time()
        if (
            not force_refresh
            and self._cached_models
            and (now - self._last_fetched_at < self._cache_ttl)
        ):
            return self._cached_models

        async with self._lock:
            # 双重检查
            if (
                not force_refresh
                and self._cached_models
                and (time.time() - self._last_fetched_at < self._cache_ttl)
            ):
                return self._cached_models

            if egress_blocked():
                return self._cached_models or [dict(m) for m in _FALLBACK_MODELS]

            # 1. 通过直接 HTTP 协议拉取
            effective_cookies = cookies
            effective_auth_user = auth_user
            effective_tier = "Free"
            auth_file = auth_file or getattr(session, "_auth_file", None)
            if not effective_cookies:
                if not auth_file:
                    try:
                        from aistudio_api.infrastructure.account.account_store import (
                            AccountStore,
                        )

                        store = AccountStore()
                        active = store.get_active_account()
                        if active:
                            auth_path = store.get_auth_path_optional(
                                active.id, require_exists=True
                            )
                            auth_file = str(auth_path) if auth_path else None
                            effective_auth_user = active.auth_user or "0"
                            effective_tier = getattr(active, "tier", "Free") or "Free"
                    except Exception:
                        pass
                if auth_file:
                    effective_cookies = load_cookies_from_auth_file(auth_file) or None
                    if session is not None and hasattr(
                        session, "get_current_auth_user"
                    ):
                        effective_auth_user = session.get_current_auth_user()
                    if session is not None and hasattr(session, "get_current_tier"):
                        effective_tier = session.get_current_tier()

            if effective_cookies:
                if expected_cookie_id is None:
                    expected_cookie_id = get_cookie_id_from_meta(auth_file)
                try:
                    models = await self._fetch_via_http(
                        effective_cookies,
                        effective_auth_user,
                        tier=effective_tier,
                        auth_file=auth_file,
                        expected_cookie_id=expected_cookie_id,
                    )
                    if models:
                        self._cached_models = models
                        self._last_fetched_at = time.time()
                        logger.info("已更新上游模型列表: count=%d", len(models))
                        try:
                            if egress_blocked():
                                return models
                            await self._fetch_quota_models_via_http(
                                effective_cookies,
                                effective_auth_user,
                                tier=effective_tier,
                                auth_file=auth_file,
                                expected_cookie_id=expected_cookie_id,
                            )
                        except Exception as qe:
                            logger.debug("拉取配额分组列表失败: %s", qe)
                        return models
                except Exception as e:
                    logger.debug("拉取模型列表失败: %s", e)
            if not self._cached_models:
                self._cached_models = [dict(m) for m in _FALLBACK_MODELS]
                self._last_fetched_at = time.time()

            return self._cached_models

    async def get_model_by_id(
        self, model_id: str, session: GatewaySession | None = None
    ) -> Mapping[str, object] | None:
        """根据 model_id 或模型别名获取单个模型元数据（含保底匹配）。"""
        discovered = await self.get_models(session=session)
        clean_target = canonical_upstream_model(model_id)
        for model_info in discovered:
            model_raw_id = str(model_info.get("id") or model_info.get("name") or "")
            model_clean_id = model_raw_id.removeprefix("models/")
            if model_clean_id == clean_target:
                return model_info
            raw_aliases = model_info.get("aliases")
            if isinstance(raw_aliases, list) and clean_target in raw_aliases:
                return model_info
        for model_info in _FALLBACK_MODELS:
            model_raw_id = str(model_info.get("id") or model_info.get("name") or "")
            model_clean_id = model_raw_id.removeprefix("models/")
            if model_clean_id == clean_target:
                return model_info
        return None

    def get_cached_model_info(self, model_id: str) -> Mapping[str, object] | None:
        """同步查询已缓存的模型元数据（不触发网络请求）。"""
        clean_target = canonical_upstream_model(model_id)
        for model_info in self._cached_models:
            model_raw_id = str(model_info.get("id") or model_info.get("name") or "")
            if model_raw_id.removeprefix("models/").lower() == clean_target:
                return model_info
            raw_aliases = model_info.get("aliases")
            if isinstance(raw_aliases, list) and any(
                str(a).lower() == clean_target for a in raw_aliases
            ):
                return model_info
        return None

    def resolve_quota_family(self, model_id: str) -> str:
        """解析模型所属的上游共享配额桶标识；未知时返回规范化模型名。"""
        clean = canonical_upstream_model(model_id)
        if clean in BASE_SPEC_BY_UPSTREAM:
            return clean
        return self._quota_family_map.get(clean, clean)

    def get_quota_family_siblings(self, model_id: str) -> tuple[str, ...]:
        """返回与目标模型共享同一上游配额桶的模型列表（含自身）。"""
        clean = canonical_upstream_model(model_id)
        if not clean:
            return ()
        family = self._quota_family_map.get(clean)
        if not family:
            return (clean,)
        members = self._quota_family_members.get(family)
        if not members:
            return (clean,)
        return tuple(members)

    def is_model_allowed_for_tier(self, model_id: str, tier: str | None) -> bool:
        """根据 config.yaml 付费规则以及缓存的 ListModels accessModes 判断指定订阅等级是否可访问该模型。"""
        from aistudio_api.infrastructure.account.cookie_parser import (
            normalize_benefit_tier,
        )

        model = canonical_upstream_model(model_id)
        if model in BASE_SPEC_BY_UPSTREAM or model == RETIRED_MODEL:
            return built_in_quota_cap(model, tier)[0] > 0
        req_tiers = self.get_required_tiers(model_id)
        if req_tiers:
            norm_tier = normalize_benefit_tier(tier).lower()
            allowed = {normalize_benefit_tier(t).lower() for t in req_tiers}
            return norm_tier in allowed
        info = self.get_cached_model_info(model_id)
        if not info:
            return True
        raw_modes = info.get("accessModes")
        if not isinstance(raw_modes, list) or not raw_modes:
            return True
        norm_tier = (tier or "Free").strip().lower()
        is_high_tier = (
            norm_tier in ("plus", "pro", "ultra")
            or "ultra" in norm_tier
            or "pro" in norm_tier
        )
        is_ultra_tier = "ultra" in norm_tier
        for mode in raw_modes:
            if mode == 3 and is_high_tier:
                return True
            if mode == 4 and is_ultra_tier:
                return True
        # 如果 accessModes 只包含 1 (Paid API key) 且不含 3/4，对所有网页端等级放行尝试
        return all(m not in (3, 4) for m in raw_modes)

    def is_paid_model(self, model_id: str) -> bool:
        """判定目标模型是否为付费模型（由 config.yaml 的 paid_model_rules 严格驱动，结合 upstream accessModes）。"""
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_paid_model_rules,
        )

        clean_m = canonical_upstream_model(model_id)
        if clean_m in BASE_SPEC_BY_UPSTREAM:
            return BASE_SPEC_BY_UPSTREAM[clean_m].requires_paid_plan
        rules = get_configured_paid_model_rules()
        for rule_cfg in rules.values():
            if not isinstance(rule_cfg, dict):
                continue
            contains = [
                str(c).lower()
                for c in (rule_cfg.get("contains") or [])
                if isinstance(c, str)
            ]
            prefixes = [
                str(p).lower()
                for p in (rule_cfg.get("prefixes") or [])
                if isinstance(p, str)
            ]
            exact = [
                str(e).removeprefix("models/").lower()
                for e in (rule_cfg.get("exact") or [])
                if isinstance(e, str)
            ]
            if (
                (exact and clean_m in exact)
                or any(clean_m.startswith(p) for p in prefixes)
                or any(c in clean_m for c in contains)
            ):
                return True

        info = self.get_cached_model_info(clean_m)
        if info:
            if info.get("paid") is True:
                return True
            modes = info.get("accessModes")
            if isinstance(modes, list) and any(m in (3, 4) for m in modes):
                return True
            codes = info.get("capabilityCodes")
            if isinstance(codes, list) and 20 in codes:
                return True
        return False

    def get_required_tier(self, model_id: str) -> str:
        """获取目标模型所需的最低账号层级（兼容现有单层级调用）。"""
        tiers = self.get_required_tiers(model_id)
        if not tiers:
            return "Free"
        return tiers[0]

    def get_required_tiers(self, model_id: str) -> list[str]:
        """获取目标模型所允许调用的账号层级列表（由 upstream accessModes 与 config.yaml 共同驱动）。"""
        clean_m = canonical_upstream_model(model_id)
        if clean_m in BASE_SPEC_BY_UPSTREAM:
            if not BASE_SPEC_BY_UPSTREAM[clean_m].requires_paid_plan:
                return []
            return [t for t in ("Pro", "Ultra", "Ultra_20X") if built_in_quota_cap(clean_m, t)[0]]
        info = self.get_cached_model_info(clean_m)
        if info:
            modes = info.get("accessModes")
            if isinstance(modes, list) and 4 in modes and 3 not in modes:
                return ["Ultra", "Ultra_20X"]

        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_paid_model_rules,
        )

        rules = get_configured_paid_model_rules()
        for rule_cfg in rules.values():
            if not isinstance(rule_cfg, dict):
                continue
            contains = [
                str(c).lower()
                for c in (rule_cfg.get("contains") or [])
                if isinstance(c, str)
            ]
            prefixes = [
                str(p).lower()
                for p in (rule_cfg.get("prefixes") or [])
                if isinstance(p, str)
            ]
            exact = [
                str(e).removeprefix("models/").lower()
                for e in (rule_cfg.get("exact") or [])
                if isinstance(e, str)
            ]
            if (
                (exact and clean_m in exact)
                or any(clean_m.startswith(p) for p in prefixes)
                or any(c in clean_m for c in contains)
            ):
                req = rule_cfg.get("required_tiers")
                if isinstance(req, list) and req:
                    return [str(t) for t in req]

        if info:
            modes = info.get("accessModes")
            if isinstance(modes, list) and 3 in modes:
                return ["Pro", "Ultra", "Ultra_20X"]
        return []

    async def _fetch_via_http(
        self,
        cookies: dict[str, str],
        auth_user: str,
        *,
        tier: str = "Free",
        auth_file: str | None = None,
        expected_cookie_id: str | None = None,
    ) -> list[dict[str, object]]:
        """通过 HTTP 客户端携带 SAPISIDHASH 拉取。"""
        import httpx

        if expected_cookie_id is None:
            expected_cookie_id = get_cookie_id_from_meta(auth_file)
        headers = build_makersuite_headers(
            cookies,
            auth_user=auth_user or "0",
            tier=tier,
            include_visit_id=True,
        )
        from aistudio_api.config import settings

        from aistudio_api.infrastructure.gateway.session import get_makersuite_rpc_url

        url = get_makersuite_rpc_url("ListModels")
        async with httpx.AsyncClient(
            timeout=10.0,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
        ) as client:
            require_egress()
            resp = await client.post(url, headers=headers, content="[]")
            await _sync_response_cookies(resp, auth_file, cookies, expected_cookie_id)
            if resp.status_code == 200:
                return self._parse_raw_models(resp.json())
        return []

    async def _fetch_quota_models_via_http(
        self,
        cookies: dict[str, str],
        auth_user: str,
        *,
        tier: str = "Free",
        auth_file: str | None = None,
        expected_cookie_id: str | None = None,
    ) -> dict[str, str]:
        """通过 ListQuotaModels RPC 拉取上游共享配额桶映射。"""
        import httpx

        if expected_cookie_id is None:
            expected_cookie_id = get_cookie_id_from_meta(auth_file)
        headers = build_makersuite_headers(
            cookies,
            auth_user=auth_user or "0",
            tier=tier,
            include_visit_id=True,
        )
        from aistudio_api.config import settings

        from aistudio_api.infrastructure.gateway.session import get_makersuite_rpc_url

        url = get_makersuite_rpc_url("ListQuotaModels")
        async with httpx.AsyncClient(
            timeout=10.0,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
        ) as client:
            require_egress()
            resp = await client.post(url, headers=headers, content="[]")
            await _sync_response_cookies(resp, auth_file, cookies, expected_cookie_id)
            if resp.status_code == 200:
                return self._parse_quota_models(resp.json())
        return {}

    def _parse_quota_models(self, raw_data: object) -> dict[str, str]:
        """解析 ListQuotaModels 响应，建立 model_id <-> quota_family 映射。"""
        if (
            not isinstance(raw_data, list)
            or not raw_data
            or not isinstance(raw_data[0], list)
        ):
            return {}

        family_map: dict[str, str] = {}
        for entry in raw_data[0]:
            if (
                not isinstance(entry, list)
                or not entry
                or not isinstance(entry[0], str)
            ):
                continue
            family_id = canonical_upstream_model(entry[0])
            if not family_id:
                continue
            raw_instances = (
                entry[4] if len(entry) > 4 and isinstance(entry[4], list) else []
            )
            for inst in raw_instances:
                if (
                    not isinstance(inst, list)
                    or not inst
                    or not isinstance(inst[0], str)
                ):
                    continue
                clean_id = canonical_upstream_model(inst[0])
                if clean_id and clean_id != RETIRED_MODEL:
                    # Never let discovery collapse two independent managed pools.
                    family_map[clean_id] = clean_id if clean_id in BASE_SPEC_BY_UPSTREAM else family_id
        if family_map:
            # 由最终归属重建成员，合并重复家族并移除跨家族的过期关联。
            family_members: dict[str, list[str]] = {}
            for model_id, family_id in family_map.items():
                family_members.setdefault(family_id, []).append(model_id)
            self._quota_family_map = family_map
            self._quota_family_members = family_members
            logger.debug(
                "已同步上游配额分组: families=%d, models=%d",
                len(family_members),
                len(family_map),
            )
        return family_map

    def _parse_raw_models(self, raw_data: object) -> list[dict[str, object]]:
        """解析 Google ListModels 的原始 protobuf 数组结构。"""
        if (
            not isinstance(raw_data, list)
            or not raw_data
            or not isinstance(raw_data[0], list)
        ):
            return []

        models: list[dict[str, object]] = []
        for item in raw_data[0]:
            if not isinstance(item, list) or not item or not isinstance(item[0], str):
                continue
            raw_id = item[0]  # e.g. "models/gemini-3.7-flash"
            model_id = raw_id.removeprefix("models/")
            canonical = canonical_upstream_model(model_id)
            if canonical == RETIRED_MODEL:
                continue
            version = (
                str(item[2]).strip()
                if len(item) > 2 and isinstance(item[2], str) and item[2].strip()
                else "001"
            )
            display_name = (
                item[3]
                if len(item) > 3 and isinstance(item[3], str) and item[3].strip()
                else model_id
            )
            description = item[4] if len(item) > 4 and isinstance(item[4], str) else ""
            input_token_limit = (
                item[5] if len(item) > 5 and isinstance(item[5], (int, float)) else 0
            )
            output_token_limit = (
                item[6] if len(item) > 6 and isinstance(item[6], (int, float)) else 0
            )
            methods = item[7] if len(item) > 7 and isinstance(item[7], list) else []
            supported_methods = [str(m) for m in methods if isinstance(m, str)]
            temperature = (
                float(item[8])
                if len(item) > 8
                and isinstance(item[8], (int, float))
                and not isinstance(item[8], bool)
                else 1.0
            )
            top_p = (
                float(item[9])
                if len(item) > 9
                and isinstance(item[9], (int, float))
                and not isinstance(item[9], bool)
                else 0.95
            )
            top_k = (
                int(item[10])
                if len(item) > 10
                and isinstance(item[10], (int, float))
                and not isinstance(item[10], bool)
                else 64
            )
            aliases = _extract_model_aliases(item[56]) if len(item) > 56 else []
            capability_codes = _extract_int_list(item[64]) if len(item) > 64 else []
            capabilities = [
                MODEL_CAPABILITY_NAMES[c]
                for c in capability_codes
                if c in MODEL_CAPABILITY_NAMES
            ]
            default_thinking_level: int | None = None
            thinking_levels: list[int] = []
            if len(item) > 71 and isinstance(item[71], list):
                t_cfg = item[71]
                if (
                    len(t_cfg) > 5
                    and isinstance(t_cfg[5], int)
                    and not isinstance(t_cfg[5], bool)
                ):
                    default_thinking_level = t_cfg[5]
                if len(t_cfg) > 6:
                    thinking_levels = _extract_int_list(t_cfg[6])
            paid = bool(
                (len(item) > 77 and item[77] == 2)
                or (len(item) > 95 and item[95] in (True, 1))
            )
            access_modes = _extract_int_list(item[82]) if len(item) > 82 else []
            is_interactions_only = bool(
                len(item) > 78
                and isinstance(item[78], list)
                and len(item[78]) > 3
                and item[78][3] == 1
            )
            has_non_chat_payload = any(
                len(item) > idx and isinstance(item[idx], list) and len(item[idx]) > 0
                for idx in (66, 68, 70, 75, 76, 89)
            )
            from aistudio_api.application.gggateway_catalog import (
                decode_list_models_thinking_levels,
            )

            thinking_level_names = decode_list_models_thinking_levels(
                thinking_levels,
                has_thinking_capability=(52 in capability_codes),
                upstream_model=model_id,
            )

            if canonical == "gemini-helium":
                model_id, raw_id = canonical, f"models/{canonical}"
                aliases = list(dict.fromkeys([*aliases, "gemini-4-helium", "4he"]))
                input_token_limit, output_token_limit = 1048576, 65536
                thinking_levels = [4, 1, 2, 3, 5]
                thinking_level_names = fallback_thinking_levels(canonical)
                paid = False

            # 过滤支持内容生成或决策评估的模型
            if not any(
                "generateContent" in str(m) or "createDecision" in str(m)
                for m in methods
            ) and not any(
                "image" in model_id
                or "veo" in model_id
                or "lyria" in model_id
                or "omni" in model_id
                or "tts" in model_id
                or "decision" in model_id
                for _ in [0]
            ):
                continue

            voices: list[str] = []
            if len(item) > 66 and isinstance(item[66], list):
                for v_row in item[66]:
                    if (
                        isinstance(v_row, list)
                        and v_row
                        and isinstance(v_row[0], str)
                        and v_row[0].strip()
                    ):
                        voices.append(v_row[0].strip())

            is_image = (
                21 in capability_codes or "image" in model_id or "imagen" in model_id
            )
            is_video = (
                20 in capability_codes
                or "veo" in model_id
                or "omni" in model_id
                or "video" in model_id
            )
            is_audio = (
                37 in capability_codes
                or 53 in capability_codes
                or "lyria" in model_id
                or "tts" in model_id
            )
            category = "flagship"
            if "createDecision" in supported_methods or "decision" in model_id:
                category = "decision"
            elif is_image:
                category = "image"
            elif is_video:
                category = "video"
            elif is_audio:
                category = "audio"
            elif "lite" in model_id or "8b" in model_id or "flash" in model_id:
                category = "flash"
            elif "gemma" in model_id:
                category = "gemma"

            models.append(
                {
                    "id": model_id,
                    "name": raw_id,
                    "version": version,
                    "displayName": display_name,
                    "description": description,
                    "category": category,
                    "inputTokenLimit": int(input_token_limit),
                    "outputTokenLimit": int(output_token_limit),
                    "supportedGenerationMethods": supported_methods
                    or [
                        "generateContent",
                        "countTokens",
                        "createCachedContent",
                    ],
                    "temperature": temperature,
                    "topP": top_p,
                    "topK": top_k,
                    "aliases": aliases,
                    "voices": voices,
                    "capabilities": capabilities,
                    "capabilityCodes": capability_codes,
                    "defaultThinkingLevel": default_thinking_level,
                    "thinkingLevels": thinking_levels,
                    "thinkingLevelNames": thinking_level_names,
                    "paid": paid,
                    "accessModes": access_modes,
                    "is_interactions_only": is_interactions_only,
                    "has_non_chat_payload": has_non_chat_payload,
                    "is_image_model": is_image,
                    "is_video_model": is_video,
                    "is_audio_model": is_audio,
                }
            )

        return models


# 单例实例
model_discovery = ModelDiscoveryService()
