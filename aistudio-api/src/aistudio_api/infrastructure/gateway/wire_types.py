"""Typed representations for the reverse-engineered AI Studio wire body."""

from __future__ import annotations

import base64
import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import IntEnum

from aistudio_api.domain.errors import TransportError

from .wire_spec import (
    DECISION_USAGE_MODALITY_NAMES, DecisionAnswerIndex, GenerationConfigIndex, JspbArray, PartIndex,
)


def _normalize_standard_base64(value: str, *, pad_standard: bool = False) -> str:
    """Normalize URL-safe (and optionally unpadded standard) Base64 strings for JSPB wire."""
    cleaned = "".join(value.split())
    if len(cleaned) < 16:
        return value
    has_urlsafe = "-" in cleaned or "_" in cleaned
    if not has_urlsafe and (not pad_standard or len(cleaned) % 4 == 0):
        return cleaned
    standard = cleaned.replace("-", "+").replace("_", "/")
    pad_len = (-len(standard)) % 4
    if pad_len:
        standard += "=" * pad_len
    try:
        base64.b64decode(standard, validate=True)
        return standard
    except Exception:
        return value


class ThinkingLevel(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    MINIMAL = 4
    XHIGH = 6


class MediaResolution(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3


class ImageOutputType(IntEnum):
    IMAGE = 2


@dataclass(frozen=True)
class AistudioThinkingConfig:
    level: ThinkingLevel | None = None
    mode: int = 1
    budget: int | None = None

    def to_wire(self) -> list[object]:
        wire = JspbArray([self.mode])
        if self.budget is not None:
            wire[1] = int(self.budget)
        if self.level is not None:
            wire[3] = int(self.level)
        return wire.compact()


@dataclass(frozen=True)
class AistudioImageOutputMode:
    output_type: ImageOutputType = ImageOutputType.IMAGE
    include_text: bool = False

    def to_wire(self) -> list[int]:
        if self.include_text:
            return [int(self.output_type), 1]
        return [int(self.output_type)]

    @classmethod
    def image_only(cls) -> AistudioImageOutputMode:
        return cls(include_text=False)

    @classmethod
    def text_and_image(cls) -> AistudioImageOutputMode:
        return cls(include_text=True)


@dataclass
class AistudioGenerationConfig:
    values: list = field(default_factory=list)

    @property
    def stop_sequences(self):
        idx = GenerationConfigIndex.STOP_SEQUENCES
        return self.values[idx] if len(self.values) > idx else None

    @stop_sequences.setter
    def stop_sequences(self, value):
        self._set_slot(GenerationConfigIndex.STOP_SEQUENCES, value)

    @property
    def max_tokens(self):
        idx = GenerationConfigIndex.MAX_TOKENS
        return self.values[idx] if len(self.values) > idx else None

    @max_tokens.setter
    def max_tokens(self, value):
        self._set_slot(GenerationConfigIndex.MAX_TOKENS, value)

    @property
    def temperature(self):
        idx = GenerationConfigIndex.TEMPERATURE
        return self.values[idx] if len(self.values) > idx else None

    @temperature.setter
    def temperature(self, value):
        self._set_slot(GenerationConfigIndex.TEMPERATURE, value)

    @property
    def top_p(self):
        idx = GenerationConfigIndex.TOP_P
        return self.values[idx] if len(self.values) > idx else None

    @top_p.setter
    def top_p(self, value):
        self._set_slot(GenerationConfigIndex.TOP_P, value)

    @property
    def top_k(self):
        idx = GenerationConfigIndex.TOP_K
        return self.values[idx] if len(self.values) > idx else None

    @top_k.setter
    def top_k(self, value):
        self._set_slot(GenerationConfigIndex.TOP_K, value)

    @property
    def response_mime_type(self):
        idx = GenerationConfigIndex.RESPONSE_MIME_TYPE
        return self.values[idx] if len(self.values) > idx else None

    @response_mime_type.setter
    def response_mime_type(self, value):
        self._set_slot(GenerationConfigIndex.RESPONSE_MIME_TYPE, value)

    @property
    def response_schema(self):
        idx = GenerationConfigIndex.RESPONSE_SCHEMA
        return self.values[idx] if len(self.values) > idx else None

    @response_schema.setter
    def response_schema(self, value):
        self._set_slot(GenerationConfigIndex.RESPONSE_SCHEMA, value)

    @property
    def presence_penalty(self):
        idx = GenerationConfigIndex.PRESENCE_PENALTY
        return self.values[idx] if len(self.values) > idx else None

    @presence_penalty.setter
    def presence_penalty(self, value):
        self._set_slot(GenerationConfigIndex.PRESENCE_PENALTY, value)

    @property
    def frequency_penalty(self):
        idx = GenerationConfigIndex.FREQUENCY_PENALTY
        return self.values[idx] if len(self.values) > idx else None

    @frequency_penalty.setter
    def frequency_penalty(self, value):
        self._set_slot(GenerationConfigIndex.FREQUENCY_PENALTY, value)

    @property
    def response_logprobs(self):
        idx = GenerationConfigIndex.RESPONSE_LOGPROBS
        return self.values[idx] if len(self.values) > idx else None

    @response_logprobs.setter
    def response_logprobs(self, value):
        self._set_slot(GenerationConfigIndex.RESPONSE_LOGPROBS, value)

    @property
    def logprobs(self):
        idx = GenerationConfigIndex.LOGPROBS
        return self.values[idx] if len(self.values) > idx else None

    @logprobs.setter
    def logprobs(self, value):
        self._set_slot(GenerationConfigIndex.LOGPROBS, value)

    @property
    def image_output_mode(self):
        idx = GenerationConfigIndex.IMAGE_OUTPUT_MODE
        return self.values[idx] if len(self.values) > idx else None

    @image_output_mode.setter
    def image_output_mode(self, value):
        if isinstance(value, AistudioImageOutputMode):
            value = value.to_wire()
        self._set_slot(GenerationConfigIndex.IMAGE_OUTPUT_MODE, value)

    @property
    def response_modalities(self):
        idx = GenerationConfigIndex.RESPONSE_MODALITIES
        return self.values[idx] if len(self.values) > idx else None

    @response_modalities.setter
    def response_modalities(self, value):
        if isinstance(value, AistudioImageOutputMode):
            value = value.to_wire()
        self._set_slot(GenerationConfigIndex.RESPONSE_MODALITIES, value)

    @property
    def speech_config(self):
        idx = GenerationConfigIndex.SPEECH_CONFIG
        return self.values[idx] if len(self.values) > idx else None

    @speech_config.setter
    def speech_config(self, value):
        self._set_slot(GenerationConfigIndex.SPEECH_CONFIG, value)

    @property
    def video_config(self):
        idx = GenerationConfigIndex.VIDEO_CONFIG
        return self.values[idx] if len(self.values) > idx else None

    @video_config.setter
    def video_config(self, value):
        self._set_slot(GenerationConfigIndex.VIDEO_CONFIG, value)

    @property
    def thinking_config(self):
        idx = GenerationConfigIndex.THINKING_CONFIG
        return self.values[idx] if len(self.values) > idx else None

    @thinking_config.setter
    def thinking_config(self, value):
        self._set_slot(GenerationConfigIndex.THINKING_CONFIG, value)

    @property
    def media_resolution(self):
        idx = GenerationConfigIndex.MEDIA_RESOLUTION
        return self.values[idx] if len(self.values) > idx else None

    @media_resolution.setter
    def media_resolution(self, value):
        if isinstance(value, MediaResolution):
            value = int(value)
        self._set_slot(GenerationConfigIndex.MEDIA_RESOLUTION, value)

    @property
    def seed(self):
        idx = GenerationConfigIndex.SEED
        return self.values[idx] if len(self.values) > idx else None

    @seed.setter
    def seed(self, value):
        self._set_slot(GenerationConfigIndex.SEED, value)

    @property
    def output_resolution(self):
        idx = GenerationConfigIndex.OUTPUT_RESOLUTION
        return self.values[idx] if len(self.values) > idx else None

    @output_resolution.setter
    def output_resolution(self, value):
        self._set_slot(GenerationConfigIndex.OUTPUT_RESOLUTION, value)

    def _set_slot(self, idx: int, value: object) -> None:
        if value is None:
            if len(self.values) > idx:
                self.values[idx] = None
                while self.values and self.values[-1] is None:
                    self.values.pop()
            return
        self._ensure_len(idx + 1)
        self.values[idx] = value

    def _ensure_len(self, size: int):
        while len(self.values) < size:
            self.values.append(None)


@dataclass
class AistudioPart:
    text: str | None = None
    inline_data: tuple[str, str] | None = None
    file_id: str | None = None
    function_call: tuple[str, object] | tuple[str, object, str] | None = None
    function_response: tuple[str, object] | tuple[str, object, str] | None = None
    executable_code: tuple[str, str] | None = None
    code_execution_result: tuple[str, str] | None = None
    thought_signature: str | None = None
    thought: bool = False
    video_metadata: dict[str, object] | None = None
    speech_metadata: dict[str, object] | None = None

    def to_wire(self) -> list[object]:
        wire = JspbArray()
        if self.thought:
            wire[PartIndex.THOUGHT_ALT_FLAG] = 1
        if self.thought_signature:
            wire[PartIndex.THOUGHT_SIGNATURE] = _normalize_standard_base64(
                self.thought_signature, pad_standard=True
            )
        if self.file_id:
            wire[PartIndex.FILE_DATA] = [self.file_id]
            return wire.compact()
        if self.inline_data:
            mime, b64 = self.inline_data
            wire[PartIndex.INLINE_DATA] = [mime, _normalize_standard_base64(b64)]
            if self.video_metadata:
                wire[40] = self.video_metadata
            return wire.compact()
        if self.video_metadata:
            wire[40] = self.video_metadata
            return wire.compact()
        if self.function_call:
            name, args = self.function_call[0], self.function_call[1]
            call_id = self.function_call[2] if len(self.function_call) > 2 else None
            function_call = [name, _encode_wire_args(args)]
            if call_id:
                function_call.append(call_id)
            wire[PartIndex.FUNCTION_CALL_ALT] = function_call
            return wire.compact()
        if self.function_response:
            name, response = self.function_response[0], self.function_response[1]
            call_id = (
                self.function_response[2] if len(self.function_response) > 2 else None
            )
            function_response = [name, _encode_wire_args(response)]
            if call_id:
                function_response.append(call_id)
            wire[PartIndex.FUNCTION_RESPONSE_ALT] = function_response
            return wire.compact()
        if self.executable_code:
            lang, code = self.executable_code
            lang_code = 1 if str(lang).upper() in ("1", "PYTHON") else 0
            wire[PartIndex.EXECUTABLE_CODE] = [lang_code, code]
            return wire.compact()
        if self.code_execution_result:
            outcome, output = self.code_execution_result
            outcome_map = {
                "OUTCOME_OK": 1,
                "OUTCOME_FAILED": 2,
                "OUTCOME_DEADLINE_EXCEEDED": 3,
            }
            outcome_code = (
                outcome_map.get(str(outcome).upper(), 1)
                if isinstance(outcome, str)
                else int(outcome)
            )
            wire[PartIndex.CODE_RESULT] = [outcome_code, output]
            return wire.compact()
        wire[PartIndex.TEXT] = self.text
        if self.speech_metadata:
            spk = self.speech_metadata.get("speaker")
            sty = self.speech_metadata.get("style")
            wire[40] = [spk, sty] if sty else [spk]
        return wire.compact()


def _encode_wire_args(value):
    if isinstance(value, dict):
        return [_encode_wire_struct_fields(value)]
    return value


def _encode_wire_struct_fields(d: dict):
    return [[key, _encode_wire_value(val)] for key, val in d.items()]


def _encode_wire_value(value):
    if value is None:
        return [0]
    if isinstance(value, bool):
        return [None, None, None, value]
    if isinstance(value, (int, float)):
        return [None, value]
    if isinstance(value, str):
        return [None, None, value]
    if isinstance(value, dict):
        return [None, None, None, None, [_encode_wire_struct_fields(value)]]
    if isinstance(value, list):
        return [
            None,
            None,
            None,
            None,
            None,
            [[_encode_wire_value(item) for item in value]],
        ]
    return [None, None, str(value)]


@dataclass
class AistudioContent:
    role: str
    parts: list[AistudioPart]

    def to_wire(self):
        return [[part.to_wire() for part in self.parts], self.role]

    @classmethod
    def from_user_prompt(
        cls,
        prompt: str,
        images: list[tuple[str, str]] | None = None,
    ) -> AistudioContent:
        parts: list[AistudioPart] = [
            AistudioPart(inline_data=item) for item in (images or [])
        ]
        parts.append(AistudioPart(text=prompt))
        return cls(role="user", parts=parts)


@dataclass
class AistudioRequest:
    model: str
    contents: list[AistudioContent]
    safety_settings: list | None
    generation_config: AistudioGenerationConfig
    snapshot: str | None
    system_instruction: AistudioContent | None
    tools: list[list] | None
    evergreen_model_uri: str | None = None
    request_flag: int | None = None
    session_token: str | None = None
    location: list | None = None
    raw_body: list = field(default_factory=list)


@dataclass
class GenerationTrace:
    """One request shared by ASGI tasks. Wire counters are cumulative per attempt."""

    count_bindings: bool = False
    attempts: int = 0
    previous_tokens: int = 0
    current_tokens: int = 0
    tool_tokens: int = 0
    generation_id: str = ""

    def start_attempt(self) -> None:
        self.attempts += 1
        self.previous_tokens += self.current_tokens
        self.current_tokens = 0
        self.tool_tokens = 0
        self.generation_id = ""

    def observe(self, total: int) -> None:
        self.current_tokens = max(self.current_tokens, total)


generation_trace: ContextVar[GenerationTrace | None] = ContextVar("generation_trace", default=None)


@dataclass
class ResponsePart:
    text: str = ""
    inline_data: tuple[str, str] | None = None
    thought: bool = False
    function_call: dict[str, object] | None = None
    function_response: dict[str, object] | None = None
    thought_signature: str = ""
    executable_code: object | None = None
    code_execution_result: object | None = None


def _coerce_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and (
            stripped.isdigit() or (stripped[0] in "+-" and stripped[1:].isdigit())
        ):
            return int(stripped)
    return None


def _parse_auxiliary_rpc_array(raw_text: str, rpc_name: str) -> list[object]:
    """读取辅助 RPC 的完整 JSON 数组，并保留标准 XSSI 前缀支持。"""
    payload = raw_text.strip()
    if payload.startswith(")]}'"):
        payload = payload[4:].lstrip()
    try:
        outer: object = json.loads(payload)
    except json.JSONDecodeError:
        raise TransportError(f"{rpc_name} 返回不可解析的 JSON。") from None
    if not isinstance(outer, list):
        raise TransportError(f"{rpc_name} 响应顶层不是数组。")
    return outer


def parse_decision_response(raw_text: str) -> dict[str, object]:
    """Parse MakerSuiteService/CreateDecision JSPB response into Decisions API JSON."""
    outer = _parse_auxiliary_rpc_array(raw_text, "CreateDecision")
    if any(value is not None and not isinstance(value, list) for value in outer[:2]):
        raise TransportError("CreateDecision 响应顶层字段不是数组。")
    answers: dict[str, dict[str, object]] = {}
    raw_answers = outer[0] if len(outer) > 0 and isinstance(outer[0], list) else []
    for entry in raw_answers:
        if (
            not isinstance(entry, list)
            or len(entry) < 2
            or not isinstance(entry[0], str)
        ):
            continue
        q_key = entry[0]
        ans = entry[1]
        if not isinstance(ans, list):
            continue
        raw_conf = (
            ans[DecisionAnswerIndex.CONFIDENCE]
            if len(ans) > DecisionAnswerIndex.CONFIDENCE
            else None
        )
        confidence = (
            float(raw_conf)
            if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool)
            else 0.0
        )

        noul_detail = (
            ans[DecisionAnswerIndex.NOUL_DETAIL]
            if len(ans) > DecisionAnswerIndex.NOUL_DETAIL
            else None
        )
        choice_detail = (
            ans[DecisionAnswerIndex.CHOICE_DETAIL]
            if len(ans) > DecisionAnswerIndex.CHOICE_DETAIL
            else None
        )
        score_detail = (
            ans[DecisionAnswerIndex.SCORE_DETAIL]
            if len(ans) > DecisionAnswerIndex.SCORE_DETAIL
            else None
        )

        if isinstance(noul_detail, list) and len(noul_detail) >= 2:
            raw_noul = noul_detail[1]
            noul_prob = (
                float(raw_noul)
                if isinstance(raw_noul, (int, float)) and not isinstance(raw_noul, bool)
                else confidence
            )
            answers[q_key] = {
                "type": "noul",
                "noul": noul_prob,
                "confidence": confidence,
            }
        elif isinstance(choice_detail, list) and len(choice_detail) >= 2:
            top_choice = str(choice_detail[0]) if choice_detail[0] is not None else ""
            probs: dict[str, float] = {}
            if isinstance(choice_detail[1], list):
                for pair in choice_detail[1]:
                    if (
                        isinstance(pair, list)
                        and len(pair) >= 2
                        and isinstance(pair[1], (int, float))
                    ):
                        probs[str(pair[0])] = float(pair[1])
            answers[q_key] = {
                "type": "choice",
                "choice": top_choice,
                "probabilities": probs,
                "confidence": confidence,
            }
        elif isinstance(score_detail, list) and len(score_detail) >= 1:
            raw_score = score_detail[0]
            score_val = (
                float(raw_score)
                if isinstance(raw_score, (int, float))
                and not isinstance(raw_score, bool)
                else 0.0
            )
            probs = {}
            if len(score_detail) > 3 and isinstance(score_detail[3], list):
                for pair in score_detail[3]:
                    if (
                        isinstance(pair, list)
                        and len(pair) >= 2
                        and isinstance(pair[1], (int, float))
                    ):
                        probs[str(pair[0])] = float(pair[1])
            legend: dict[str, str] = {}
            if len(score_detail) > 4 and isinstance(score_detail[4], list):
                for pair in score_detail[4]:
                    if isinstance(pair, list) and len(pair) >= 2:
                        legend[str(pair[0])] = str(pair[1])
            answers[q_key] = {
                "type": "score",
                "score": score_val,
                "legend": legend,
                "probabilities": probs,
                "confidence": confidence,
            }

    usage_raw = outer[1] if len(outer) > 1 and isinstance(outer[1], list) else []
    total_in = _coerce_int(usage_raw[0] if len(usage_raw) > 0 else None) or 0
    total_tok = _coerce_int(usage_raw[9] if len(usage_raw) > 9 else None)
    if total_tok is None:
        total_tok = total_in
    by_modality: list[dict[str, object]] = []
    if len(usage_raw) > 1 and isinstance(usage_raw[1], list):
        for mod_entry in usage_raw[1]:
            if isinstance(mod_entry, list) and len(mod_entry) >= 2:
                mod_code = _coerce_int(mod_entry[0])
                mod_tokens = _coerce_int(mod_entry[1]) or 0
                mod_name = DECISION_USAGE_MODALITY_NAMES.get(
                    mod_code or 0, f"unknown_{mod_code}"
                )
                by_modality.append({"modality": mod_name, "tokens": mod_tokens})

    return {
        "answers": answers,
        "usage": {
            "total_input_tokens": total_in,
            "input_tokens_by_modality": by_modality,
            "total_output_tokens": 0,
            "total_tokens": total_tok,
        },
    }


def parse_count_tokens_response(raw_text: str) -> dict[str, object]:
    """Parse MakerSuiteService/CountTokens JSPB response."""
    outer = _parse_auxiliary_rpc_array(raw_text, "CountTokens")
    raw_total = outer[0] if outer else None
    total = _coerce_int(raw_total)
    if raw_total is not None and total is None:
        raise TransportError("CountTokens 响应 token 总数不是整数。")
    result: dict[str, object] = {"totalTokens": total or 0}
    cached = _coerce_int(outer[3] if len(outer) > 3 else None)
    if cached is not None:
        result["cachedContentTokenCount"] = cached
    modality_map = {1: "TEXT", 2: "IMAGE", 3: "AUDIO", 4: "VIDEO", 5: "DOCUMENT"}
    if len(outer) > 5 and isinstance(outer[5], list):
        details: list[dict[str, object]] = []
        for entry in outer[5]:
            if isinstance(entry, list) and len(entry) >= 2:
                m_code = _coerce_int(entry[0])
                t_cnt = _coerce_int(entry[1])
                if m_code is not None and t_cnt is not None:
                    details.append(
                        {
                            "modality": modality_map.get(
                                m_code, "MODALITY_UNSPECIFIED"
                            ),
                            "tokenCount": t_cnt,
                        }
                    )
        if details:
            result["promptTokensDetails"] = details
    return result
