"""Model API User-Agent security engine (anti-scalper OneAPI/NewAPI relay & anti-script filter).

Inspired by casino.soliumbra.com's model-security User-Agent policy:
- `off`: record observed User-Agents without flagging or blocking
- `audit`: allow requests through, but flag accounts hitting denylist rules
- `denylist`: block requests matching denylist rules (OneAPI/NewAPI Go-http-client, curl, batch scripts)
- `allowlist`: block denylist rules AND require matching at least one allowlist rule (SillyTavern/Node/Browser)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

VALID_UA_MODES = ("off", "audit", "denylist", "allowlist")

DEFAULT_UA_DENYLIST: list[str] = [
    "Go-http-client",
    "One-API",
    "New-API",
    "VoAPI",
    "Veloera",
    "Done-Hub",
    "Songquan",
    "python-requests",
    "python-httpx",
    "Python-urllib",
    "aiohttp/",
    "curl/",
    "Wget/",
    "Scrapy/",
    "<empty>",
]

DEFAULT_UA_ALLOWLIST: list[str] = [
    "SillyTavern",
    "RisuAI",
    "undici",
    "node-fetch",
    "Node.js",
    "node/",
    "Mozilla/5.0",
]


@dataclass(frozen=True)
class UAVerdict:
    allowed: bool
    flagged: bool
    matched_rule: str = ""
    normalized_ua: str = ""
    mode: str = "audit"


def parse_ua_patterns(raw: str | list[str] | None, *, fallback: list[str] | None = None) -> list[str]:
    """Parse newline/JSON-array pattern config into a deduplicated list."""
    if raw is None:
        return list(fallback or [])
    items: list[str] = []
    if isinstance(raw, list):
        candidates = [str(x) for x in raw]
    else:
        text = str(raw).strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    candidates = [str(x) for x in parsed]
                else:
                    candidates = text.splitlines()
            except Exception:
                candidates = text.splitlines()
        else:
            candidates = text.splitlines()
    for c in candidates:
        cleaned = c.strip()
        if cleaned and cleaned not in items:
            items.append(cleaned)
    return items


def serialize_ua_patterns(patterns: str | list[str] | None) -> str:
    return "\n".join(parse_ua_patterns(patterns))


def normalize_ua(user_agent: str | None) -> str:
    cleaned = (user_agent or "").strip()
    return cleaned[:280] if cleaned else "<empty>"


def match_ua_rule(normalized_ua: str, pattern: str) -> bool:
    pat = (pattern or "").strip()
    if not pat:
        return False
    if pat.lower() in ("<empty>", "empty"):
        return normalized_ua == "<empty>"
    if normalized_ua == "<empty>":
        return False
    if pat.startswith("re:"):
        expr = pat[3:].strip()
        if not expr:
            return False
        try:
            return re.search(expr, normalized_ua, flags=re.IGNORECASE) is not None
        except re.error:
            return False
    return pat.lower() in normalized_ua.lower()


def find_matching_rule(normalized_ua: str, patterns: list[str]) -> str:
    for pat in patterns:
        if match_ua_rule(normalized_ua, pat):
            return pat
    return ""


def evaluate_user_agent(
    user_agent: str | None,
    *,
    mode: str = "audit",
    denylist: list[str] | None = None,
    allowlist: list[str] | None = None,
) -> UAVerdict:
    """Evaluate a client User-Agent against the configured security mode."""
    norm_mode = (mode or "audit").strip().lower()
    if norm_mode not in VALID_UA_MODES:
        norm_mode = "audit"
    norm_ua = normalize_ua(user_agent)
    deny_rules = DEFAULT_UA_DENYLIST if denylist is None else denylist
    allow_rules = DEFAULT_UA_ALLOWLIST if allowlist is None else allowlist

    if norm_mode == "off":
        return UAVerdict(allowed=True, flagged=False, matched_rule="", normalized_ua=norm_ua, mode="off")

    deny_hit = find_matching_rule(norm_ua, deny_rules)

    if norm_mode == "audit":
        if deny_hit:
            return UAVerdict(
                allowed=True,
                flagged=True,
                matched_rule=deny_hit,
                normalized_ua=norm_ua,
                mode="audit",
            )
        return UAVerdict(allowed=True, flagged=False, matched_rule="", normalized_ua=norm_ua, mode="audit")

    if norm_mode == "denylist":
        if deny_hit:
            return UAVerdict(
                allowed=False,
                flagged=True,
                matched_rule=deny_hit,
                normalized_ua=norm_ua,
                mode="denylist",
            )
        return UAVerdict(allowed=True, flagged=False, matched_rule="", normalized_ua=norm_ua, mode="denylist")

    # allowlist mode
    if deny_hit:
        return UAVerdict(
            allowed=False,
            flagged=True,
            matched_rule=f"deny:{deny_hit}",
            normalized_ua=norm_ua,
            mode="allowlist",
        )
    allow_hit = find_matching_rule(norm_ua, allow_rules)
    if allow_hit:
        return UAVerdict(
            allowed=True,
            flagged=False,
            matched_rule=allow_hit,
            normalized_ua=norm_ua,
            mode="allowlist",
        )
    return UAVerdict(
        allowed=False,
        flagged=True,
        matched_rule="<not-in-allowlist>",
        normalized_ua=norm_ua,
        mode="allowlist",
    )
