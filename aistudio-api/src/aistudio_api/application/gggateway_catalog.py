"""GGGateway-compatible standardized model catalog, thinking-level variants, and quota caps.

Mirrors ``GoldenglowMeow/GGGateway`` (``AppModels.swift``, ``PlaygroundCatalogModel.swift``,
``ModelQuotaStore.swift``, ``MakerSuiteWireEncoder.swift``):
1. Standardized model IDs: ``pg-<upstreamModel>`` (while accepting bare ``<upstreamModel>`` on input).
2. 1:1 per-model AI Studio Playground quota caps (never lumping distinct Flash / Flash-Lite models).
3. Dynamic MakerSuite ``ListModels`` chat-model filtering (capability ``1`` text output, excluding
   non-chat media/live/TTS/interactions-only capabilities ``[19,20,21,22,26,37,53]``, ``-latest``
   aliases, and ``gemma-*`` open-weight models per station policy).
4. Automatic thinking-level suffix expansion & resolution:
   ``-minimal`` (wire 4), ``-low`` (wire 1), ``-medium`` (wire 2), ``-high`` (wire 3), ``-xhigh`` (wire 6).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

CANONICAL_THINKING_LEVELS: tuple[str, ...] = (
    "MINIMAL",
    "LOW",
    "MEDIUM",
    "HIGH",
    "XHIGH",
)

THINKING_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("-minimal", "MINIMAL"),
    ("-low", "LOW"),
    ("-medium", "MEDIUM"),
    ("-high", "HIGH"),
    ("-xhigh", "XHIGH"),
)

# MakerSuite ListModels row[71][6] enum code -> canonical level name
LIST_MODELS_THINKING_CODES: dict[int, str] = {
    1: "LOW",
    2: "MEDIUM",
    3: "HIGH",
    4: "MINIMAL",
    5: "XHIGH",  # EXTRA_HIGH on ListModels proto, wire encoded as 6 on GenerateContent
}

# MakerSuite GenerateContent wire code (MakerSuiteWireEncoder.swift line 82)
WIRE_THINKING_CODES: dict[str, int] = {
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "MINIMAL": 4,
    "XHIGH": 6,
}

THINKING_RANK: dict[str, int] = {
    "MINIMAL": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "XHIGH": 4,
}

NON_CHAT_CAPABILITY_CODES: frozenset[int] = frozenset({19, 20, 21, 22, 26, 37, 53})

LEGACY_UPSTREAM_ALIASES: dict[str, str] = {
    "gemini-4-helium": "gemini-helium",
}


@dataclass(frozen=True)
class BaseModelSpec:
    upstream_model: str
    display_title: str
    min_tier: str  # "Free" | "Pro" | "Ultra"
    requires_paid_plan: bool
    default_min_claim: int
    default_max_claim: int
    sort_order: int

    @property
    def pg_id(self) -> str:
        return f"pg-{self.upstream_model}"


# Authoritative 10 built-in base models from GGGateway AppModels.swift
GGGATEWAY_BASE_MODELS: tuple[BaseModelSpec, ...] = (
    BaseModelSpec(
        upstream_model="gemini-4-carbon",
        display_title="pg-gemini-4-carbon",
        min_tier="Ultra",
        requires_paid_plan=True,
        default_min_claim=10,
        default_max_claim=30,
        sort_order=10,
    ),
    BaseModelSpec(
        upstream_model="gemini-4-neon",
        display_title="pg-gemini-4-neon",
        min_tier="Pro",
        requires_paid_plan=True,
        default_min_claim=10,
        default_max_claim=30,
        sort_order=20,
    ),
    BaseModelSpec(
        upstream_model="gemini-3.1-pro-preview",
        display_title="pg-gemini-3.1-pro-preview",
        min_tier="Pro",
        requires_paid_plan=False,
        default_min_claim=10,
        default_max_claim=30,
        sort_order=30,
    ),
    BaseModelSpec(
        upstream_model="gemini-4-hydrogen",
        display_title="pg-gemini-4-hydrogen",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=40,
    ),
    BaseModelSpec(
        upstream_model="gemini-helium",
        display_title="pg-gemini-helium",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=45,
    ),
    BaseModelSpec(
        upstream_model="gemini-3.8-flash",
        display_title="pg-gemini-3.8-flash",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=50,
    ),
    BaseModelSpec(
        upstream_model="gemini-3.6-flash",
        display_title="pg-gemini-3.6-flash",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=60,
    ),
    BaseModelSpec(
        upstream_model="gemini-3-flash-preview",
        display_title="pg-gemini-3-flash-preview",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=70,
    ),
    BaseModelSpec(
        upstream_model="gemini-3.5-flash-lite",
        display_title="pg-gemini-3.5-flash-lite",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=80,
    ),
    BaseModelSpec(
        upstream_model="gemini-3.1-flash-lite",
        display_title="pg-gemini-3.1-flash-lite",
        min_tier="Free",
        requires_paid_plan=False,
        default_min_claim=30,
        default_max_claim=50,
        sort_order=90,
    ),
)

BASE_SPEC_BY_UPSTREAM: dict[str, BaseModelSpec] = {
    spec.upstream_model: spec for spec in GGGATEWAY_BASE_MODELS
}


@dataclass(frozen=True)
class ParsedGGModel:
    raw_name: str
    upstream_model: str
    pg_id: str
    thinking_level: str | None


def fallback_thinking_levels(upstream_model: str) -> list[str]:
    """Exact port of GGGateway ``PlaygroundModelCatalog.fallbackThinkingLevels(for:)``."""
    lower = canonical_upstream_model(upstream_model)
    if lower == "gemini-helium":
        return ["MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"]
    if lower in ("gemini-4-hydrogen", "gemini-4-neon"):
        return ["LOW", "MEDIUM", "HIGH", "XHIGH"]
    if lower in (
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
    ):
        return ["MINIMAL", "LOW", "MEDIUM", "HIGH"]
    if lower.startswith("gemini-3") or lower.startswith("gemini-4"):
        return ["LOW", "MEDIUM", "HIGH"]
    return []


def decode_list_models_thinking_levels(
    raw_codes: Iterable[int] | None,
    *,
    has_thinking_capability: bool,
    upstream_model: str,
) -> list[str]:
    """Decode ``row[71][6]`` capability-52 thinking codes into ordered canonical levels."""
    if not has_thinking_capability:
        fb = fallback_thinking_levels(upstream_model)
        return fb
    mapped = {
        LIST_MODELS_THINKING_CODES[int(c)]
        for c in (raw_codes or ())
        if isinstance(c, int) and not isinstance(c, bool) and int(c) in LIST_MODELS_THINKING_CODES
    }
    if mapped:
        return [lv for lv in CANONICAL_THINKING_LEVELS if lv in mapped]
    fb = fallback_thinking_levels(upstream_model)
    return fb if fb else ["LOW", "MEDIUM", "HIGH"]


def effective_thinking_levels(
    upstream_model: str,
    discovered_info: Mapping[str, Any] | None = None,
) -> list[str]:
    """Resolve supported thinking levels for ``upstream_model`` from live discovery or fallback."""
    clean = canonical_upstream_model(upstream_model)
    if discovered_info is not None:
        raw_named = discovered_info.get("thinkingLevelNames")
        if isinstance(raw_named, list) and raw_named:
            allowed = {str(x).strip().upper() for x in raw_named if str(x).strip()}
            ordered = [lv for lv in CANONICAL_THINKING_LEVELS if lv in allowed]
            if ordered:
                return ordered
        cap_codes = discovered_info.get("capabilityCodes")
        raw_codes = discovered_info.get("thinkingLevels")
        if isinstance(cap_codes, list) and cap_codes:
            if 52 not in cap_codes:
                return []
            return decode_list_models_thinking_levels(
                raw_codes if isinstance(raw_codes, list) else None,
                has_thinking_capability=True,
                upstream_model=clean,
            )
    return fallback_thinking_levels(clean)


def clamp_thinking_level(
    requested_level: str | None,
    upstream_model: str,
    discovered_info: Mapping[str, Any] | None = None,
) -> str | None:
    """Clamp a requested thinking level to the closest supported level for ``upstream_model``."""
    if not requested_level:
        return None
    norm = requested_level.strip().upper()
    if norm == "EXTRA_HIGH":
        norm = "XHIGH"
    if norm in ("NONE", "OFF", "DISABLE", "DISABLED", "0"):
        return None
    supported = effective_thinking_levels(upstream_model, discovered_info)
    if not supported:
        return None
    if norm in supported:
        return norm
    rank = THINKING_RANK.get(norm)
    if rank is None:
        return None
    ranked = [(cand, THINKING_RANK[cand]) for cand in supported if cand in THINKING_RANK]
    if not ranked:
        return None
    if rank < ranked[0][1]:
        return ranked[0][0]
    if rank > ranked[-1][1]:
        return ranked[-1][0]
    return min(ranked, key=lambda item: abs(item[1] - rank))[0]


def parse_model_name(raw_name: str | None) -> ParsedGGModel | None:
    """Parse ``[models/][pg-]<upstream>[-minimal|-low|-medium|-high|-xhigh]``."""
    name = str(raw_name or "").strip()
    if name.startswith("models/"):
        name = name[len("models/") :].strip()
    if not name:
        return None
    orig = name
    thinking_level: str | None = None
    lower_name = name.lower()
    for suffix, lv in THINKING_SUFFIXES:
        if lower_name.endswith(suffix):
            thinking_level = lv
            name = name[: -len(suffix)]
            break
    if name.lower().startswith("pg-"):
        upstream = name[3:].strip().lower()
    else:
        upstream = name.strip().lower()
    if not upstream:
        return None
    upstream = LEGACY_UPSTREAM_ALIASES.get(upstream, upstream)
    return ParsedGGModel(
        raw_name=orig,
        upstream_model=upstream,
        pg_id=f"pg-{upstream}",
        thinking_level=thinking_level,
    )


def canonical_upstream_model(raw_name: str | None) -> str:
    parsed = parse_model_name(raw_name)
    if parsed is not None:
        return parsed.upstream_model
    clean = str(raw_name or "").strip().removeprefix("models/").lower()
    if clean.startswith("pg-"):
        clean = clean[3:]
    return LEGACY_UPSTREAM_ALIASES.get(clean, clean)


def canonical_pg_model(raw_name: str | None) -> str:
    up = canonical_upstream_model(raw_name)
    return f"pg-{up}" if up else ""


def is_excluded_upstream_model(upstream_model: str) -> bool:
    """Exclude ``-latest`` aliases, Gemma open-weight models, and non-chat media/decision models."""
    m = (upstream_model or "").strip().lower().removeprefix("models/")
    if m.startswith("pg-"):
        m = m[3:]
    if not m:
        return True
    if m.endswith("-latest"):
        return True
    if m == "gemma" or m.startswith("gemma-"):
        return True
    for bad in ("image", "imagen", "veo", "lyria", "tts", "omni", "decision", "embedding", "aqa"):
        if bad in m:
            return True
    return False


def is_chat_catalog_entry(model_info: Mapping[str, Any]) -> bool:
    """Check whether a ``model_discovery`` entry qualifies as an AI Studio Playground chat model."""
    raw_id = str(model_info.get("id") or model_info.get("name") or "").removeprefix("models/")
    up = canonical_upstream_model(raw_id)
    if is_excluded_upstream_model(up):
        return False
    methods = model_info.get("supportedGenerationMethods")
    if isinstance(methods, list) and methods and "generateContent" not in [str(x) for x in methods]:
        return False
    if (
        model_info.get("is_image_model")
        or model_info.get("is_video_model")
        or model_info.get("is_audio_model")
        or model_info.get("is_interactions_only")
        or model_info.get("has_non_chat_payload")
    ):
        return False
    cap_codes = model_info.get("capabilityCodes")
    if isinstance(cap_codes, list) and cap_codes:
        if 1 not in cap_codes:
            return False
        if any(c in NON_CHAT_CAPABILITY_CODES for c in cap_codes):
            return False
    return True


def built_in_quota_cap(upstream_model: str, tier: str | None) -> tuple[int, int]:
    """Return ``(max_requests, max_tokens)`` per account per PT day matching GGGateway ``ModelQuotaStore``."""
    m = canonical_upstream_model(upstream_model)
    t_raw = str(tier or "Free").strip().lower()
    if "ultra" in t_raw:
        eff = "ultra"
    elif "pro" in t_raw:
        eff = "pro"
    else:
        eff = "free"

    table: dict[str, dict[str, tuple[int, int]]] = {
        "gemini-4-carbon": {
            "free": (0, 0),
            "pro": (0, 0),
            "ultra": (150, 20_000_000),
        },
        "gemini-4-neon": {
            "free": (0, 0),
            "pro": (50, 15_000_000),
            "ultra": (100, 15_000_000),
        },
        "gemini-4-hydrogen": {
            "free": (50, 10_000_000),
            "pro": (100, 25_000_000),
            "ultra": (150, 35_000_000),
        },
        "gemini-helium": {
            "free": (50, 10_000_000),
            "pro": (100, 25_000_000),
            "ultra": (150, 35_000_000),
        },
        "gemini-3.1-pro-preview": {
            "free": (0, 0),
            "pro": (50, 13_000_000),
            "ultra": (100, 16_000_000),
        },
        "gemini-3.8-flash": {
            "free": (50, 5_000_000),
            "pro": (100, 25_000_000),
            "ultra": (150, 30_000_000),
        },
        "gemini-3.6-flash": {
            "free": (50, 5_000_000),
            "pro": (100, 25_000_000),
            "ultra": (150, 30_000_000),
        },
        "gemini-3-flash-preview": {
            "free": (50, 5_000_000),
            "pro": (100, 11_000_000),
            "ultra": (150, 15_000_000),
        },
        "gemini-3.5-flash-lite": {
            "free": (100, 11_000_000),
            "pro": (100, 25_000_000),
            "ultra": (150, 30_000_000),
        },
        "gemini-3.1-flash-lite": {
            "free": (100, 5_000_000),
            "pro": (100, 11_000_000),
            "ultra": (150, 15_000_000),
        },
    }
    if m in table:
        return table[m][eff]
    # Dynamic fallback for newly launched AI Studio chat models
    fallback = {
        "free": (50, 10_000_000),
        "pro": (100, 20_000_000),
        "ultra": (150, 30_000_000),
    }
    return fallback[eff]
