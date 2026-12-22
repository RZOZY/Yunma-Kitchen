"""In-memory coding risk inspection and legacy UA policy helpers."""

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


CODING_CLIENT_UA_PATTERNS = [
    "Claude-Code", "Codex", "Cline", "Roo-Code", "Aider", "Cursor/", "Windsurf",
    *DEFAULT_UA_DENYLIST,
]
CODING_TOOL_NAMES = frozenset("""
    bash write_to_file apply_diff replace_in_file str_replace_editor str_replace_based_edit_tool
    execute_command run_command edit_file read_file write_file list_dir grep_search find_by_name
    multi_replace_file_content replace_file_content create_file
""".split())


@dataclass(frozen=True)
class RiskInspectionResult:
    blocked: bool
    reason_code: str
    risk_reason: str
    normalized_ua: str
    signal_type: str = ""


def _instruction_text(content):
    if isinstance(content, dict):
        content = content.get("parts", [content])
    if isinstance(content, str):
        return content
    parts = []
    for part in content if isinstance(content, list) else ():
        value = part.get("text") if isinstance(part, dict) else part
        if isinstance(value, str):
            parts.append(value)
    return "\n".join(parts)


def inspect_coding_and_client_risk(
    user_agent: str | None, request_body: bytes | dict | None = b"", protocol: str = "openai",
) -> RiskInspectionResult:
    ua = normalize_ua(user_agent)
    clean = RiskInspectionResult(False, "", "", ua)

    def block(reason, signal):
        return RiskInspectionResult(True, "coding_client_blocked", reason, ua, signal)

    if user_agent is not None:
        matched = find_matching_rule(ua, CODING_CLIENT_UA_PATTERNS)
        if matched:
            return block(f"UA命中:{matched}", "ua")
    if not request_body:
        return clean
    try:
        body = request_body if isinstance(request_body, dict) else json.loads(request_body)
    except (ValueError, TypeError, RecursionError):
        return clean
    if not isinstance(body, dict):
        return clean
    hits = set()
    tools = body.get("tools")
    for tool in tools if isinstance(tools, list) else ():
        if not isinstance(tool, dict):
            continue
        declarations = tool.get("functionDeclarations")
        items = [tool, tool.get("function")]
        if isinstance(declarations, list):
            items.extend(declarations)
        for item in items:
            name = item.get("name") if isinstance(item, dict) else None
            if isinstance(name, str) and name.lower() in CODING_TOOL_NAMES:
                hits.add(name.lower())
    if hits:
        return block(f"携带编程工具:{','.join(sorted(hits)[:4])}", "tools")

    instructions = [body.get("systemInstruction")]
    messages = body.get("messages")
    if isinstance(messages, list):
        instructions.extend(m.get("content") for m in messages
                            if isinstance(m, dict) and m.get("role") in ("system", "developer"))
    for content in instructions:
        text = _instruction_text(content)
        if (("<environment_details>" in text and any(marker in text for marker in
                ("# VSCode", "# Current Workspace", "Act Mode", "Plan Mode")))
                or "You are Claude Code, Anthropic's official CLI" in text
                or (("You are Cline," in text or "You are Roo," in text) and "TOOL USE" in text)
                or "<write_to_file>" in text or "<apply_diff>" in text):
            return block("命中IDE编程Agent结构特征", "harness")
    return clean
