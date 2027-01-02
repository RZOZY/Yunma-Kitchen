"""Preflight estimates match the upstream character and media budgets."""
from __future__ import annotations

import json
import os
import re

from .buckets import normalize_base_model

CARBON = "pg-gemini-4-carbon"
GOVERNED = {CARBON, "pg-gemini-4-neon", "pg-gemini-helium"}
THRESHOLDS = {
    "carbon_ticket_tokens": 80000, "carbon_hard_max": 120000,
    "neon_pro_ticket_tokens": 100000, "neon_pro_hard_max": 200000,
}
POOL_MIN_BM = {"carbon": 133333, "neon_pro": 133333}
MAX_OUTPUT_TOKENS = 65_536

# Ideographs, punctuation, kana, Hangul, compatibility and fullwidth forms.
_CJK = re.compile(
    r"[\u1100-\u11ff\u2e80-\u2fff\u3000-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    r"\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\ufe30-\ufe4f\uff01-\uffef"
    r"\U0001b000-\U0001b16f\U00020000-\U0002fa1f\U00030000-\U000323af]"
)


def pool_prefix(bucket_id):
    return "carbon" if bucket_id == CARBON else "neon_pro"


def snapshot_benchmark(snapshot):
    if not isinstance(snapshot, dict):
        return 0
    for key in ("sliding_benchmark_tokens", "p75_benchmark_tokens", "min_benchmark_tokens"):
        raw = snapshot.get(key)
        if isinstance(raw, str) and raw.isdecimal() and len(raw) <= 18:
            raw = int(raw)
        if type(raw) in (int, float) and 1 <= raw < 2**63:
            return int(raw)
    return 0


def thresholds(settings=None, pool_min_bm=None):
    """Legacy display names mirror the fixed ticket units. Overrides are ignored."""
    return {**THRESHOLDS, **{p + "_tier1_max": THRESHOLDS[p + "_ticket_tokens"] for p in POOL_MIN_BM}}


def _serialized(value):
    if value is None or value == [] or value == {}:
        return 0
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if value.isascii():
        return (len(value) + 3) // 4
    ascii_chars = len(value.encode("ascii", "ignore"))
    non_ascii = len(value) - ascii_chars
    return (ascii_chars + 3) // 4 + 2 * non_ascii - len(_CJK.findall(value))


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
    limit = None
    if protocol == "openai":
        limit = data.get("max_completion_tokens")
        if limit is None:
            limit = data.get("max_tokens")
    elif protocol == "gemini":
        # AliasChoices uses the first present key, even when its value is null or empty.
        config = data.get("generationConfig", data.get("generation_config"))
        if isinstance(config, dict):
            limit = config.get("maxOutputTokens", config.get("max_output_tokens"))
    if limit is None:
        limit = 0
    elif type(limit) is not int or limit <= 0:
        # Upstream may coerce an explicit value above the configured floor.
        limit = MAX_OUTPUT_TOKENS
    return estimate_input_tokens(data, protocol), limit


def _effective_output_limit(output_limit):
    """Mirror AI Studio's output_policy for governed text models, including pre-parsed budgets."""
    try:
        floor = int(os.getenv("AISTUDIO_MAX_OUTPUT_TOKENS", str(MAX_OUTPUT_TOKENS)))
    except ValueError:
        floor = MAX_OUTPUT_TOKENS
    if floor > 0:
        output_limit = max(output_limit, floor)
    # Without a floor or an explicit limit, the model can still use its full budget.
    return min(output_limit, MAX_OUTPUT_TOKENS) if output_limit > 0 else MAX_OUTPUT_TOKENS


def worst_total_tokens(est_input_tokens, output_limit):
    output_cap = _effective_output_limit(output_limit)
    return (5 * est_input_tokens + 3) // 4 + output_cap + 8192


def ticket_count(total_tokens, unit):
    return max(1, (total_tokens + unit - 1) // unit)


def governed_model(model):
    # Use the same recursive alias stripping as bucket resolution, including 流式扛截断-.
    return "pg-" + normalize_base_model(model) in GOVERNED


def slots_bound(tokens, benchmark):
    return 1 if benchmark <= 0 else tokens // benchmark + 1
