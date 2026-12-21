"""GGGateway-standardized 1:1 AI Studio Playground model entries & bucket resolution.

Every AI Studio Playground chat model has its own independent daily quota counter on Google's side,
so each model entry is represented 1:1 by its GGGateway canonical ID ``pg-<upstreamModel>``
(never lumping 3.8-flash / 3.6-flash / 3-flash-preview or 3.5-flash-lite / 3.1-flash-lite together).
Thinking-level variants (``-minimal``, ``-low``, ``-medium``, ``-high``, ``-xhigh``) and transport
prefixes (``抗截断-``, ``流式扛截断-``) resolve back to their parent ``pg-<upstreamModel>`` entry.
"""

from __future__ import annotations

import re
from typing import Any

DEFAULT_MODEL_BUCKETS: list[dict[str, Any]] = [
    {
        "id": "pg-gemini-4-carbon",
        "display_name": "pg-gemini-4-carbon",
        "match_patterns": ["gemini-4-carbon", "pg-gemini-4-carbon"],
        "default_daily_limit": 25,
        "min_claim": 10,
        "max_claim": 30,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 10,
    },
    {
        "id": "pg-gemini-4-neon",
        "display_name": "pg-gemini-4-neon",
        "match_patterns": ["gemini-4-neon", "pg-gemini-4-neon"],
        "default_daily_limit": 25,
        "min_claim": 10,
        "max_claim": 30,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 20,
    },
    {
        "id": "pg-gemini-3.1-pro-preview",
        "display_name": "pg-gemini-3.1-pro-preview",
        "match_patterns": ["gemini-3.1-pro-preview", "pg-gemini-3.1-pro-preview"],
        "default_daily_limit": 25,
        "min_claim": 10,
        "max_claim": 30,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 30,
    },
    {
        "id": "pg-gemini-4-hydrogen",
        "display_name": "pg-gemini-4-hydrogen",
        "match_patterns": ["gemini-4-hydrogen", "pg-gemini-4-hydrogen"],
        "default_daily_limit": 40,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 40,
    },
    {
        "id": "pg-gemini-helium",
        "display_name": "pg-gemini-helium",
        "match_patterns": ["gemini-helium", "pg-gemini-helium", "gemini-4-helium", "pg-gemini-4-helium"],
        "default_daily_limit": 40,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 45,
    },
    {
        "id": "pg-gemini-3.8-flash",
        "display_name": "pg-gemini-3.8-flash",
        "match_patterns": ["gemini-3.8-flash", "pg-gemini-3.8-flash"],
        "default_daily_limit": 50,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 50,
    },
    {
        "id": "pg-gemini-3.6-flash",
        "display_name": "pg-gemini-3.6-flash",
        "match_patterns": ["gemini-3.6-flash", "pg-gemini-3.6-flash"],
        "default_daily_limit": 50,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 60,
    },
    {
        "id": "pg-gemini-3-flash-preview",
        "display_name": "pg-gemini-3-flash-preview",
        "match_patterns": ["gemini-3-flash-preview", "pg-gemini-3-flash-preview"],
        "default_daily_limit": 50,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 70,
    },
    {
        "id": "pg-gemini-3.5-flash-lite",
        "display_name": "pg-gemini-3.5-flash-lite",
        "match_patterns": ["gemini-3.5-flash-lite", "pg-gemini-3.5-flash-lite"],
        "default_daily_limit": 50,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 80,
    },
    {
        "id": "pg-gemini-3.1-flash-lite",
        "display_name": "pg-gemini-3.1-flash-lite",
        "match_patterns": ["gemini-3.1-flash-lite", "pg-gemini-3.1-flash-lite"],
        "default_daily_limit": 50,
        "min_claim": 30,
        "max_claim": 50,
        "daily_pool_override": -1,
        "enabled": True,
        "sort_order": 90,
    },
]

# Legacy 7-series IDs -> GGGateway standardized 1:1 pg- IDs for seamless DB & API migration
LEGACY_BUCKET_TO_PG_ID: dict[str, str] = {
    "4c": "pg-gemini-4-carbon",
    "4n": "pg-gemini-4-neon",
    "4he": "pg-gemini-helium",
    "4h": "pg-gemini-4-hydrogen",
    "3.1-pro": "pg-gemini-3.1-pro-preview",
    "3.8-flash": "pg-gemini-3.8-flash",
    "flash-lite": "pg-gemini-3.5-flash-lite",
}

LEGACY_UPSTREAM_ALIASES: dict[str, str] = {
    "gemini-4-helium": "gemini-helium",
}

_THINKING_SUFFIX_RE = re.compile(r"-(minimal|low|medium|high|xhigh)$", re.IGNORECASE)
_STRIP_PREFIXES = (
    "models/",
    "pg-",
    "流式扛截断-",
    "抗截断-",
    "anti-truncation-",
    "antitrunc-",
    "续写-",
    "continue-",
    "continuation-",
)
_STRIP_SUFFIXES = ("-缓存",)
_EXCLUDED_KEYWORDS = ("image", "imagen", "veo", "lyria", "tts", "omni", "decision", "embedding", "aqa")


def normalize_base_model(model: str | None) -> str:
    """Normalize a model ID to its canonical upstream AI Studio ID (e.g. ``gemini-helium``)."""
    text = str(model or "").strip()
    if not text:
        return ""
    changed = True
    while changed:
        changed = False
        lower = text.lower()
        for prefix in _STRIP_PREFIXES:
            if lower.startswith(prefix.lower()):
                text = text[len(prefix) :]
                changed = True
                break
        for suffix in _STRIP_SUFFIXES:
            if text.endswith(suffix):
                text = text[: -len(suffix)]
                changed = True
                break
    text = _THINKING_SUFFIX_RE.sub("", text).strip().lower()
    while text.startswith("pg-"):
        text = text[3:].strip()
    return LEGACY_UPSTREAM_ALIASES.get(text, text)


def canonicalize_bucket_id(bucket_or_model: str | None) -> str:
    """Convert any legacy bucket ID or bare upstream model ID to its standardized ``pg-<model>`` ID."""
    raw = str(bucket_or_model or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in LEGACY_BUCKET_TO_PG_ID:
        return LEGACY_BUCKET_TO_PG_ID[low]
    base = normalize_base_model(raw)
    if base in LEGACY_BUCKET_TO_PG_ID:
        return LEGACY_BUCKET_TO_PG_ID[base]
    if base.startswith("gemini-") and not is_excluded_ai_studio_model(base):
        return f"pg-{base}"
    return raw


def is_excluded_ai_studio_model(upstream_model: str | None) -> bool:
    """Return True for non-chat, retired, Gemma, or ``-latest`` alias models."""
    m = (upstream_model or "").strip().lower().removeprefix("models/")
    if m.startswith("pg-"):
        m = m[3:]
    if not m or m.endswith("-latest"):
        return True
    if m == "gemma" or m.startswith("gemma-"):
        return True
    return any(kw in m for kw in _EXCLUDED_KEYWORDS)


def is_google_family_model(model: str | None) -> bool:
    """Return True if ``model`` targets Google Gemini / Gemma / Veo / Imagen rather than external upstreams."""
    norm = normalize_base_model(model)
    return norm.startswith(("gemini-", "gemma-", "veo-", "imagen-", "learnlm-"))


def resolve_bucket(model: str | None, buckets: list[dict[str, Any]] | None = None) -> str:
    """Resolve a model name to its 1:1 ``pg-<upstreamModel>`` entry ID (or ``other``)."""
    norm = normalize_base_model(model)
    if not norm or is_excluded_ai_studio_model(norm):
        return "other"
    pg_cand = f"pg-{norm}"
    active_buckets = buckets if buckets is not None else DEFAULT_MODEL_BUCKETS
    ordered = sorted(
        [b for b in active_buckets if b.get("enabled", True)],
        key=lambda b: (int(b.get("sort_order", 100)), str(b.get("id", ""))),
    )
    # Pass 1: exact 1:1 match against bucket id (pg-<norm> or <norm>) or exact pattern
    for bucket in ordered:
        bid = str(bucket.get("id") or "").strip()
        if not bid:
            continue
        bid_low = bid.lower()
        if bid_low in (pg_cand, norm):
            return bid
        patterns = [normalize_base_model(str(p)) for p in (bucket.get("match_patterns") or []) if str(p).strip()]
        raw_patterns = [str(p).strip().lower() for p in (bucket.get("match_patterns") or []) if str(p).strip()]
        if norm in patterns or norm in raw_patterns or pg_cand in raw_patterns:
            return bid

    # Pass 2: custom admin-created wildcard/substring buckets (only for non-pg custom buckets)
    best_bid = ""
    best_len = -1
    for bucket in ordered:
        bid = str(bucket.get("id") or "").strip()
        if not bid or bid.lower().startswith("pg-"):
            continue
        for p in bucket.get("match_patterns") or []:
            pat = str(p).strip().lower()
            if pat and pat in norm and len(pat) > best_len:
                best_len = len(pat)
                best_bid = bid
    if best_bid:
        return best_bid
    return "other"


def is_model_allowed(model: str | None, allowed_models: list[str] | None, buckets: list[dict[str, Any]] | None = None) -> bool:
    """Check whether a requested model is permitted by a key/tier whitelist."""
    if not allowed_models:
        return True
    norm = normalize_base_model(model)
    if not norm:
        return True
    bucket_id = resolve_bucket(model, buckets).lower()
    for entry in allowed_models:
        raw = str(entry or "").strip().lower()
        if not raw:
            continue
        if raw in ("*", "all"):
            return True
        if raw.endswith("*") and (norm.startswith(raw[:-1]) or f"pg-{norm}".startswith(raw[:-1])):
            return True
        canon_entry = canonicalize_bucket_id(raw).lower()
        if normalize_base_model(raw) == norm or raw == bucket_id or canon_entry == bucket_id:
            return True
    return False
