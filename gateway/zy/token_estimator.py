"""Preflight estimates match the upstream character and media budgets."""
from __future__ import annotations

import json

from .buckets import normalize_base_model

CARBON = "pg-gemini-4-carbon"
GOVERNED = {CARBON, "pg-gemini-4-neon", "pg-gemini-3.1-pro-preview"}
THRESHOLDS = {
    "carbon_ticket_tokens": 80000, "carbon_hard_max": 120000,
    "neon_pro_ticket_tokens": 100000, "neon_pro_hard_max": 200000,
}
POOL_MIN_BM = {"carbon": 133333, "neon_pro": 150000}


def pool_prefix(bucket_id):
    return "carbon" if bucket_id == CARBON else "neon_pro"


def snapshot_benchmark(snapshot):
    raw = snapshot.get("min_benchmark_tokens") if isinstance(snapshot, dict) else None
    if isinstance(raw, str) and raw.isdecimal() and len(raw) <= 18:
        raw = int(raw)
    return raw if type(raw) is int and 0 < raw < 2**63 else 0


def thresholds(settings, pool_min_bm=None):
    values = {}
    for key, default in THRESHOLDS.items():
        if key.endswith("_ticket_tokens"):
            default = settings.get(key.replace("_ticket_tokens", "_tier1_max"), default)
        raw = str(settings.get(key, default)).strip()
        if not raw.isdecimal() or len(raw) > 10 or not 0 < int(raw) <= 2**31 - 1:
            raise ValueError("Token 阈值必须为正整数")
        values[key] = int(raw)
    for prefix, fallback in POOL_MIN_BM.items():
        unit = values[prefix + "_ticket_tokens"]
        benchmark = (pool_min_bm or {}).get(prefix) or fallback
        if ((prefix + "_ticket_tokens" in settings and prefix + "_tier1_max" not in settings) and unit < 10000) or unit > benchmark:
            raise ValueError(f"{prefix} 单票当量须在 10000 至 {benchmark} Token 之间且小于输入硬上限")
        if unit >= values[prefix + "_hard_max"]:
            raise ValueError(f"{prefix} 单票当量须小于输入硬上限")
        values[prefix + "_tier1_max"] = unit
    return values


def _serialized(value):
    if value is None or value == [] or value == {}:
        return 0
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return (len(value) + 3) // 4


def _parts(value):
    if isinstance(value, list):
        return sum(map(_parts, value))
    if not isinstance(value, dict):
        return _serialized(value)
    total = 0
    for key, item in value.items():
        if key in ("content", "parts", "text"):
            total += _parts(item)
        elif key in ("image_url", "input_image", "inlineData", "inline_data", "fileData", "file_data",
                     "input_audio", "video_url", "file"):
            media = item if isinstance(item, dict) else {}
            mime = str(media.get("mimeType") or media.get("mime_type") or key).lower()
            total += 258 if "image" in mime else 2048 if "video" in mime else 1024
        elif key not in ("role", "type", "thought", "thoughtSignature", "thought_signature"):
            total += _serialized(item)
    return total


def estimate_input_tokens(body, protocol="openai"):
    return sum(_parts(body.get(k)) for k in (
        "messages", "contents", "systemInstruction", "system_instruction", "system", "prompt", "input"
    )) + _serialized(body.get("tools")) + _serialized(body.get("functions"))


def request_budget(request_body, protocol="openai"):
    try:
        data = request_body if isinstance(request_body, dict) else json.loads(request_body or "{}")
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        return 0, 0
    config = data.get("generationConfig") or data.get("generation_config") or {}
    options = [data.get("max_tokens"), data.get("max_completion_tokens"), data.get("max_output_tokens")]
    if isinstance(config, dict):
        options.extend((config.get("maxOutputTokens"), config.get("max_output_tokens")))
    maximum = max((int(x) for x in options if str(x).isdecimal() and len(str(x)) < 19), default=0)
    return estimate_input_tokens(data, protocol), maximum


def worst_total_tokens(est_input_tokens, output_limit):
    output_cap = min(output_limit, 65536) if output_limit > 0 else 65536
    return (5 * est_input_tokens + 3) // 4 + output_cap + 8192


def ticket_count(total_tokens, unit):
    return max(1, (total_tokens + unit - 1) // unit)


def governed_model(model):
    # Use the same recursive alias stripping as bucket resolution, including 流式扛截断-.
    return "pg-" + normalize_base_model(model) in GOVERNED


def slots_bound(tokens, benchmark):
    return 1 if benchmark <= 0 else tokens // benchmark + 1
