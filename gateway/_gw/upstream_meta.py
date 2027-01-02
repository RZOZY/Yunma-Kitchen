"""Private upstream accounting, independent of client-visible usage."""
from __future__ import annotations

import json
from dataclasses import dataclass


def _counter(value, previous):
    if isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else previous


def _include_separate_reasoning(raw, usage):
    # Gemini thoughts are normalized by cache_store. OpenAI's nested
    # completion_tokens_details normally breaks down an inclusive total.
    if not usage or not isinstance(raw, dict):
        return
    details = raw.get("completion_tokens_details") or {}
    nested = details.get("reasoning_tokens") if isinstance(details, dict) else None
    reasoning = nested or raw.get("reasoning_tokens")
    completion = raw.get("completion_tokens", raw.get("output_tokens"))
    if type(reasoning) is not int or reasoning <= 0 or type(completion) is not int or completion < 0:
        return
    total = raw.get("total_tokens")
    if ((not total and not nested) or reasoning > completion
            or (type(total) is int and total >= usage["prompt_tokens"] + completion + reasoning)):
        usage["completion_tokens"] = max(usage["completion_tokens"], completion + reasoning)


@dataclass
class UpstreamMeta:
    tokens: int = 0
    retries: int = 0
    pool_state_version: str | None = None

    def read_headers(self, headers):
        if not headers:
            return
        self.tokens = _counter(headers.get("X-Upstream-Physical-Tokens"), self.tokens)
        self.retries = _counter(headers.get("X-Upstream-Retry-Count"), self.retries)

    def strip_event(self, event: bytes) -> bytes:
        """Called only after the SSE reader has reassembled a complete event."""
        marker = b": zy-upstream-meta"
        if marker not in event:
            return event
        public = bytearray()
        for line in event.splitlines(keepends=True):
            if not line.startswith(marker):
                public.extend(line)
                continue
            try:
                fields = json.loads(line[len(marker):])
            except (ValueError, RecursionError):
                continue  # Never expose a malformed private comment either.
            if isinstance(fields, dict):
                self.tokens = _counter(fields.get("physical_tokens"), self.tokens)
                self.retries = _counter(fields.get("retries"), self.retries)
                version = fields.get("pool_state_version")
                if isinstance(version, str):
                    self.pool_state_version = version
        return bytes(public) if public.strip() else b""
