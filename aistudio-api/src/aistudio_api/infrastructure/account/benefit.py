"""Wire format of GetAiStudioBenefitTier. An absent enum grants no evidence."""

from __future__ import annotations

import json
from typing import NamedTuple

BENEFIT_TIER_TO_NAME: dict[int, str] = {
    0: "Free",
    1: "Pro",
    2: "Ultra",
    3: "Plus",
}


class BenefitProbeResult(NamedTuple):
    alive: bool
    status_code: int
    reason: str
    confirmed_tier: str | None = None


def parse_confirmed_tier(raw_data: object) -> str | None:
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data.strip().removeprefix(")]}'").strip())
        except (ValueError, RecursionError):
            return None
    if not isinstance(raw_data, list) or not raw_data or type(raw_data[0]) is not int:
        return None
    return BENEFIT_TIER_TO_NAME.get(raw_data[0])


def parse_benefit_tier_response(raw_data: object) -> str:
    """解析 GetAiStudioBenefitTier 响应数组为标准权益名称 (Free / Pro / Ultra / Plus)。"""
    if isinstance(raw_data, str):
        text = raw_data.strip().removeprefix(")]}'").strip()
        if text.startswith("[,"):
            text = "[null," + text[2:]
        try:
            raw_data = json.loads(text)
        except Exception:
            return "Free"
    if not isinstance(raw_data, list) or not raw_data or raw_data[0] is None:
        return "Free"
    val = raw_data[0]
    if isinstance(val, bool):
        return "Free"
    if isinstance(val, (int, float)):
        return BENEFIT_TIER_TO_NAME.get(int(val), "Free")
    return "Free"
