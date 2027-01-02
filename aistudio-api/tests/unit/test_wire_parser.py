"""Unit tests for wire_parser module."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from aistudio_api.infrastructure.gateway.wire_parser import (
    WIRE_USAGE_TOOL_TOKENS,
    _coerce_int,
    _decode_wire_struct,
    _decode_wire_value,
    _iter_response_chunks,
    merge_usage_snapshots,
    parse_chunk_usage,
    parse_response_chunk,
    parse_response_part,
    parse_text_output,
    parse_usage_metadata,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def test_coerce_int():
    assert _coerce_int(True) is None
    assert _coerce_int(False) is None
    assert _coerce_int(42) == 42
    assert _coerce_int(42.0) == 42
    assert _coerce_int(42.5) is None
    assert _coerce_int("123") == 123
    assert _coerce_int("-123") == -123
    assert _coerce_int("+123") == 123
    assert _coerce_int("abc") is None
    assert _coerce_int(None) is None


def test_decode_wire_value_and_struct():
    # Value with >= 3 items where item[2] is present
    val = ["skip", "skip", "actual_value"]
    assert _decode_wire_value(val) == "actual_value"

    # Struct pairs
    pairs = [["key1", "val1"], ["key2", "val2"]]
    decoded = _decode_wire_struct(pairs)
    assert decoded == {"key1": "val1", "key2": "val2"}


def test_iter_response_chunks():
    assert _iter_response_chunks([]) == []
    assert _iter_response_chunks(None) == []

    chunk1 = [["candidate1"]]
    chunk2 = [["candidate2"]]
    top_level = [chunk1, chunk2]
    assert _iter_response_chunks(top_level) == [chunk1, chunk2]

    nested = [[chunk1, chunk2]]
    assert _iter_response_chunks(nested) == [chunk1, chunk2]


def test_parse_usage_metadata():
    assert parse_usage_metadata(None) == {}
    assert parse_usage_metadata("invalid") == {}
    assert parse_usage_metadata([None, None, None, None]) == {}
    raw = [10, 20, 30, 5, {"prompt": "details"}, None, None, None, None, 15]
    parsed = parse_usage_metadata(raw)
    assert parsed["prompt_tokens"] == 10
    assert parsed["completion_tokens"] == 35  # visible (20) + reasoning (15)
    assert parsed["total_tokens"] == 45
    assert parsed["upstream_total_tokens"] == 30
    assert parsed["cached_tokens"] == 5
    details = parsed.get("completion_tokens_details")
    assert isinstance(details, dict)
    assert details.get("reasoning_tokens") == 15
    assert details.get("visible_tokens") == 20

    # parse_chunk_usage
    chunk = ["model", None, raw]
    assert parse_chunk_usage(chunk) == parsed
    assert parse_chunk_usage("not_a_list") == {}


def test_parse_response_part():
    assert parse_response_part("not_a_list").text == ""

    # Part with reasoning/thinking flag at index 10
    part_with_thought = [
        None,
        "thinking text",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        True,
    ]
    parsed = parse_response_part(part_with_thought)
    assert parsed.text == "thinking text"
    assert parsed.thought is True
    assert parsed.function_call is None
    # Part with thought at index 12 (AI Studio variant)
    part_variant = [
        None,
        "reasoning variant",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        1,
    ]
    parsed_variant = parse_response_part(part_variant)
    assert parsed_variant.text == "reasoning variant"
    assert parsed_variant.thought is True

    # Part with code execution
    part_code = [
        None,
        "",
        None,
        None,
        None,
        None,
        None,
        None,
        "print('hello')",
        "output: hello",
    ]
    parsed_code = parse_response_part(part_code)
    assert parsed_code.executable_code == "print('hello')"
    assert parsed_code.code_execution_result == "output: hello"

    # Guard against content blocks [parts, role] or role string misinterpreted as text part
    content_block = [[[None, "actual content"]], "model"]
    parsed_cb = parse_response_part(content_block)
    assert parsed_cb.text == ""

    # Guard against 2-element role tuple, while preserving valid text parts whose text is a role word
    role_part = [["nested"], "model"]
    assert parse_response_part(role_part).text == ""
    assert parse_response_part(["user", "user"]).text == ""
    assert parse_response_part([None, "model"]).text == "model"
    assert parse_response_part([None, "user"]).text == "user"


def test_parse_response_chunk_empty():
    assert parse_response_chunk([]).text == ""
    assert parse_response_chunk([[]]).text == ""
    assert parse_response_chunk([["not_a_list"]]).text == ""


def test_parse_text_output_fallback():
    output = parse_text_output("invalid json")
    assert output.text == ""
    assert output.candidates == []


def test_parse_image_output_keeps_only_final_images_in_images_field():
    raw = (FIXTURES / "test_image_output.json").read_text()
    output = parse_text_output(raw)

    assert len(output.images) == 1
    assert len(output.reasoning_images) == 1
    assert output.images[0].mime == "image/jpeg"
    assert output.reasoning_images[0].mime == "image/jpeg"
    assert output.images[0].data != output.reasoning_images[0].data
    assert output.thinking.startswith("**Envisioning a Kitty Scene**")


def test_decode_wire_struct_with_three_element_array():
    from aistudio_api.infrastructure.gateway.wire_parser import (
        _decode_wire_struct,
    )

    raw = [["city", "San Francisco", "extra_field"]]
    decoded = _decode_wire_struct(raw)
    assert decoded == {"city": "San Francisco"}


def test_decode_wire_value_booleans_and_numbers():
    # Value booleans (JSPB boolean compression 0/1 and explicit bool)
    assert _decode_wire_value([None, None, None, 0]) is False
    assert _decode_wire_value([None, None, None, 1]) is True
    assert _decode_wire_value([None, None, None, False]) is False
    assert _decode_wire_value([None, None, None, True]) is True

    # Value numbers
    assert _decode_wire_value([None, 0]) == 0
    assert _decode_wire_value([None, 42]) == 42
    assert _decode_wire_value([None, 3.14]) == 3.14

    # Null value
    assert _decode_wire_value([0]) is None

    # Strings
    assert _decode_wire_value([None, None, "hello"]) == "hello"

    # Plain non-list
    assert _decode_wire_value("raw_str") == "raw_str"
    assert _decode_wire_value(123) == 123
    assert _decode_wire_value(True) is True


def test_decode_wire_list_single_string_preserves_array():
    from aistudio_api.infrastructure.gateway.wire_parser import (
        _decode_wire_struct,
    )

    # Value node containing a single string item inside repeated ListValue
    raw = [
        [
            "items",
            [
                None,
                None,
                None,
                None,
                None,
                [[None, None, "task1"]],
            ],
        ]
    ]
    decoded = _decode_wire_struct(raw)
    assert decoded == {"items": ["task1"]}


def test_decode_wire_list_single_struct_preserves_array():
    from aistudio_api.infrastructure.gateway.wire_parser import (
        _decode_wire_struct,
    )

    # Simulating ask tool: single question struct inside repeated ListValue
    raw = [
        [
            "questions",
            [
                None,
                None,
                None,
                None,
                None,
                [
                    [
                        [
                            None,
                            None,
                            None,
                            None,
                            [
                                ["id", [None, None, "storage"]],
                                ["question", [None, None, "Database?"]],
                                ["multi", [None, None, None, 0]],
                            ],
                        ]
                    ]
                ],
            ],
        ]
    ]
    decoded = _decode_wire_struct(raw)
    assert decoded == {
        "questions": [
            {
                "id": "storage",
                "question": "Database?",
                "multi": False,
            }
        ]
    }


def test_decode_wire_list_empty_list_returns_list_not_dict():
    from aistudio_api.infrastructure.gateway.wire_parser import (
        _decode_wire_struct,
    )

    raw = [
        [
            "empty_list",
            [
                None,
                None,
                None,
                None,
                None,
                [],
            ],
        ]
    ]
    decoded = _decode_wire_struct(raw)
    assert decoded == {"empty_list": []}
    assert isinstance(decoded["empty_list"], list)


def test_parse_response_chunk_with_ask_tool_payload():
    # Full chunk containing ask tool call with single question dict
    chunk: list[object] = [
        [
            [
                [
                    [
                        [
                            None,
                            None,
                            None,
                            [
                                "ask",
                                [
                                    [
                                        "questions",
                                        [
                                            None,
                                            None,
                                            None,
                                            None,
                                            None,
                                            [
                                                [
                                                    [
                                                        None,
                                                        None,
                                                        None,
                                                        None,
                                                        [
                                                            [
                                                                "id",
                                                                [None, None, "storage"],
                                                            ],
                                                            [
                                                                "multi",
                                                                [None, None, None, 0],
                                                            ],
                                                            ["recommended", [None, 0]],
                                                        ],
                                                    ]
                                                ]
                                            ],
                                        ],
                                    ]
                                ],
                                "call_ask_123",
                            ],
                        ]
                    ]
                ],
                "model",
            ],
            1,
        ]
    ]
    candidate = parse_response_chunk(chunk)
    assert len(candidate.function_calls) == 1
    fc = candidate.function_calls[0]
    assert fc["name"] == "ask"
    assert fc["call_id"] == "call_ask_123"
    args = fc["args"]
    assert isinstance(args, dict)
    assert args == {
        "questions": [
            {
                "id": "storage",
                "multi": False,
                "recommended": 0,
            }
        ]
    }


@pytest.mark.parametrize(("reported", "expected"), [
    (None, 145), (0, 145), (135, 135), (140, 140), (145, 145), (160, 160),
])
def test_tool_tokens_total_never_adds_tools_to_reported_total(reported, expected):
    from aistudio_api.application.token_estimator import merge_or_estimate_usage

    counts = [100, 20, reported, None, None, None, None, "10", None, 15]
    assert WIRE_USAGE_TOOL_TOKENS == 7
    parsed = parse_usage_metadata(counts)
    assert parsed["completion_tokens_details"]["tool_tokens"] == 10
    assert parsed["total_tokens"] == expected
    assert parsed["upstream_total_tokens"] == reported
    settled = merge_or_estimate_usage(parsed, est_input=80)
    assert settled["completion_tokens_details"]["tool_tokens"] == 10
    assert settled["total_tokens"] == expected


def test_tool_tokens_survive_partial_and_repeated_snapshots():
    tools = parse_usage_metadata([None] * 7 + [17])
    assert tools["total_tokens"] == 17
    usage = merge_usage_snapshots(parse_usage_metadata([50, 4]), tools)
    usage = merge_usage_snapshots(usage, tools)
    assert usage["total_tokens"] == 71
    final = merge_usage_snapshots(usage, parse_usage_metadata([50, 10, 77]))
    assert final["completion_tokens_details"]["tool_tokens"] == 17
    assert final["total_tokens"] == 77


def _frame(rid, text, total, index=0):
    primary = [[[[None, text]], "model"], None, index]
    extra = [[[[None, "secondary"]], "model"], 1, 1]
    return [[primary, extra], None, [5, total - 5, total], None, None, None, None, rid]


def test_only_first_slot_and_primary_generation_contribute_text_and_usage():
    frames = [
        _frame("generation-main", "A", 10),
        _frame("generation-draft", "discard", 900),
        _frame("generation-main", "discard", 500, index=1),
        _frame(None, "B", 15),
        [None, None, [5, 15, 20], None, None, None, None, "generation-main"],
        _frame("generation-draft", "discard", 999),
    ]
    output = parse_text_output(json.dumps([frames]))
    assert output.response_id == "generation-main"
    assert output.text == "AB"
    assert output.usage["total_tokens"] == 20


def test_stream_filters_drafts_and_resets_primary_on_retry():
    from aistudio_api.infrastructure.gateway.wire_types import GenerationTrace, generation_trace

    trace = GenerationTrace()
    token = generation_trace.set(trace)
    try:
        trace.start_attempt()
        main = _frame("primary", "ok", 12)
        assert parse_chunk_usage(main)["total_tokens"] == 12
        assert parse_response_chunk(main).text == "ok"
        assert not parse_response_chunk(_frame("draft", "wrong", 500)).text
        assert not parse_chunk_usage(_frame("draft", "wrong", 500))
        assert trace.current_tokens == 12
        trace.start_attempt()
        retry = _frame("retry", "new", 20)
        assert parse_chunk_usage(retry)["total_tokens"] == 20
        assert parse_response_chunk(retry).text == "new"
        assert trace.previous_tokens + trace.current_tokens == 32
    finally:
        generation_trace.reset(token)
