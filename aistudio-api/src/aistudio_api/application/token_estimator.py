from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from typing import Any, Protocol


class NormalizedGeminiRequest(Protocol):
    contents: Any
    system_instruction: Any
    tools: Any


# Unified ideographs (including extensions), CJK punctuation, kana, Hangul
# syllables/jamo and fullwidth forms. Count ASCII across the whole text.
_ONE_TOKEN = re.compile(
    r"[\u1100-\u11ff\u2e80-\u2fdf\u3000-\u30ff\u3130-\u318f\u31f0-\u31ff"
    r"\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff"
    r"\ufe30-\ufe4f\uff01-\uff60\uff66-\uffdc\uffe0-\uffe6"
    r"\U0001aff0-\U0001afff\U0001b000-\U0001b16f\U00020000-\U000323af]"
)
_NON_ASCII = re.compile(r"[^\x00-\x7f]")
CHARS_PER_TOKEN = 4
IMAGE_BASE_TOKENS = 258
AUDIO_BASE_TOKENS = 1024
VIDEO_BASE_TOKENS = 2048
DOCUMENT_BASE_TOKENS = 1024
MEDIA_BASE_TOKENS = 1024


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(obj, Mapping):
            value = obj.get(name)
        else:
            value = getattr(obj, name, None)
        if value is not None:
            return value
    return default


def _estimate_text_tokens(text: str | None) -> int:
    if not text:
        return 0
    if text.isascii():
        return (len(text) + 3) // CHARS_PER_TOKEN
    non_ascii = len(_NON_ASCII.findall(text))
    ascii_chars = len(text) - non_ascii
    single = len(_ONE_TOKEN.findall(text))
    return (ascii_chars + 3) // CHARS_PER_TOKEN + single + 2 * (non_ascii - single)


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: getattr(value, field.name)
            for field in fields(value)
        }
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if hasattr(value, "__dict__"):
        return vars(value)
    return str(value)


def _estimate_json_tokens(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return _estimate_text_tokens(value)
    if isinstance(value, (Mapping, list, tuple)) and not value:
        return 0

    serialized = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        default=_json_default,
    )
    return _estimate_text_tokens(serialized)


def _estimate_media_tokens(media: Any) -> int:
    mime_type = str(
        _get(media, "mime_type", "mimeType", default="")
    ).lower()

    if mime_type.startswith("image/"):
        return IMAGE_BASE_TOKENS
    if mime_type.startswith("audio/"):
        return AUDIO_BASE_TOKENS
    if mime_type.startswith("video/"):
        return VIDEO_BASE_TOKENS
    if mime_type == "application/pdf":
        return DOCUMENT_BASE_TOKENS
    return MEDIA_BASE_TOKENS


def _estimate_content_tokens(value: Any) -> int:
    if value is None:
        return 0

    if isinstance(value, str):
        return _estimate_text_tokens(value)

    if isinstance(value, (list, tuple)):
        return sum(_estimate_content_tokens(item) for item in value)

    if isinstance(value, (bytes, bytearray, memoryview)):
        return MEDIA_BASE_TOKENS if value else 0

    parts = _get(value, "parts")
    if parts is not None:
        return _estimate_content_tokens(parts)

    tokens = 0
    recognized = False

    text = _get(value, "text")
    if text is not None:
        recognized = True
        tokens += _estimate_text_tokens(str(text))

    for names in (
        ("inline_data", "inlineData"),
        ("file_data", "fileData"),
    ):
        media = _get(value, *names)
        if media is not None:
            recognized = True
            tokens += _estimate_media_tokens(media)

    for names in (
        ("function_call", "functionCall"),
        ("function_response", "functionResponse"),
        ("executable_code", "executableCode"),
        ("code_execution_result", "codeExecutionResult"),
    ):
        payload = _get(value, *names)
        if payload is not None:
            recognized = True
            tokens += _estimate_json_tokens(payload)

    if recognized:
        return tokens

    if (
        _get(value, "mime_type", "mimeType") is not None
        and _get(value, "data") is not None
    ):
        return _estimate_media_tokens(value)

    return _estimate_json_tokens(value)


def estimate_normalized_input_tokens(
    normalized: NormalizedGeminiRequest,
) -> int:
    # Each generation retry is normalized once, before any account rebind.
    from aistudio_api.infrastructure.gateway.wire_types import generation_trace

    trace = generation_trace.get()
    if trace is not None:
        trace.start_attempt()
    contents = _get(normalized, "contents")
    system_instruction = _get(
        normalized,
        "system_instruction",
        "systemInstruction",
    )
    tools = _get(normalized, "tools")

    return (
        _estimate_content_tokens(contents)
        + _estimate_content_tokens(system_instruction)
        + _estimate_json_tokens(tools)
    )


def _merge_count(
    raw_value: int | None,
    estimate: int,
    *,
    observed: bool,
) -> int:
    if raw_value is None:
        return estimate
    if raw_value == 0 and observed:
        return estimate
    return raw_value


def merge_or_estimate_usage(
    raw_usage: dict | None,
    *,
    est_input: int,
    visible_text: str = "",
    thinking_text: str = "",
    tool_calls: list | None = None,
    media_count: int = 0,
) -> dict:
    usage = raw_usage or {}
    details = _get(
        usage,
        "completion_tokens_details",
        default={},
    )
    prompt_details = _get(
        usage,
        "prompt_tokens_details",
        default={},
    )

    raw_prompt = _get(
        usage,
        "prompt_tokens",
        "promptTokenCount",
        "prompt_token_count",
    )
    raw_completion = _get(
        usage,
        "completion_tokens",
    )
    raw_total = _get(
        usage,
        "total_tokens",
        "totalTokenCount",
        "total_token_count",
    )
    raw_cached = _get(
        usage,
        "cached_tokens",
        "cachedContentTokenCount",
        "cached_content_token_count",
        default=_get(prompt_details, "cached_tokens"),
    )

    raw_reasoning = _get(
        details,
        "reasoning_tokens",
        default=_get(
            usage,
            "reasoning_tokens",
            "thoughtsTokenCount",
            "thoughts_token_count",
        ),
    )
    raw_visible = _get(
        details,
        "visible_tokens",
        default=_get(
            usage,
            "visible_tokens",
            "candidatesTokenCount",
            "candidates_token_count",
        ),
    )

    upstream_total_tokens = usage.get(
        "upstream_total_tokens",
        raw_total,
    )
    original_reasoning = details.get(
        "raw_reasoning_tokens",
        raw_reasoning,
    )
    original_visible = details.get(
        "raw_visible_tokens",
        raw_visible,
    )

    raw_visible = original_visible
    raw_reasoning = original_reasoning
    est_input = max(0, est_input)
    media_count = max(0, media_count)

    observed_visible = bool(visible_text or tool_calls or media_count)
    observed_reasoning = bool(thinking_text)

    est_visible = (
        _estimate_text_tokens(visible_text)
        + _estimate_json_tokens(tool_calls)
        + media_count * MEDIA_BASE_TOKENS
    )
    est_reasoning = _estimate_text_tokens(thinking_text)

    prompt_tokens = _merge_count(
        raw_prompt,
        est_input,
        observed=False,
    )

    reasoning_tokens = _merge_count(
        raw_reasoning,
        est_reasoning,
        observed=observed_reasoning,
    )

    if raw_visible is None and raw_completion is not None:
        derived_visible = max(0, raw_completion - reasoning_tokens)
        if derived_visible > 0:
            raw_visible = derived_visible

    visible_tokens = _merge_count(
        raw_visible,
        est_visible,
        observed=observed_visible,
    )

    completion_tokens = visible_tokens + reasoning_tokens
    total_tokens = max(raw_total or 0, upstream_total_tokens or 0,
                       prompt_tokens + completion_tokens)

    from aistudio_api.infrastructure.gateway.wire_types import generation_trace

    trace = generation_trace.get()
    if trace is not None:
        trace.observe(total_tokens)
        trace.tool_tokens = details.get("tool_tokens", 0)
    cached_tokens = raw_cached if raw_cached is not None else 0

    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": cached_tokens,
        "upstream_total_tokens": upstream_total_tokens,
        "completion_tokens_details": {
            "tool_tokens": details.get("tool_tokens", 0),
            "reasoning_tokens": reasoning_tokens,
            "visible_tokens": visible_tokens,
            "raw_reasoning_tokens": original_reasoning,
            "raw_visible_tokens": original_visible,
        },
    }
