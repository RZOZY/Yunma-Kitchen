"""Read the gateway's atomic Mihomo decision before each outbound RPC."""

from __future__ import annotations

import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from aistudio_api.domain.errors import RequestError

# The gateway renews a verified decision on its 30-second controller check.
_MAX_AGE = 120
# On a stack restart the API can come up before the gateway. An allow decision
# from the previous run must not authorize startup probes or user RPCs.
_READER_STARTED_AT = time.time()


def _gate_path() -> tuple[Path, bool]:
    root = os.getenv("EGG_DATA_DIR", "").strip()
    api_dir = os.getenv("AISTUDIO_DATA_DIR", "").strip()
    managed = bool(root or os.getenv("GATEWAY_PORT"))
    if root:
        data = Path(root)
    elif api_dir:
        # Native installs use data/aistudio. Compose sees only that mounted directory.
        data = Path(api_dir)
        if data.name == "aistudio":
            managed = True
            if not (data / "mihomo").is_dir():
                data = data.parent
    else:
        data = Path(__file__).resolve().parents[5] / "data"
    path = data / "mihomo" / "egress_gate.json"
    return path, managed or (data / "mihomo" / "config.yaml").is_file() or path.is_file()


def egress_blocked() -> bool:
    path, managed = _gate_path()
    try:
        state = json.loads(path.read_bytes())
    except FileNotFoundError:
        # A standalone API without a gateway has no Mihomo publisher.
        return managed
    except (OSError, ValueError, RecursionError):
        return True
    if not isinstance(state, dict) or state.get("blocked") is not False or state.get("config_blocked"):
        return True
    updated = state.get("updated_at")
    now = time.time()
    return type(updated) not in (float, int) or not max(_READER_STARTED_AT, now - _MAX_AGE) <= updated <= now


class EgressBlocked(RequestError):
    """A local routing failure provides no evidence about account credentials."""


def require_egress() -> None:
    if egress_blocked():
        raise EgressBlocked(503, "egress_blocked: 台湾出口暂不可用，请稍后重试。")


@asynccontextmanager
async def google_client(client: httpx.AsyncClient | None = None, *, timeout=10.0, follow_redirects=False):
    """Guard each HTTPX send, including redirects and requests on a borrowed client."""
    from aistudio_api.config import settings

    async def check_request(_request: httpx.Request) -> None:
        require_egress()

    require_egress()
    if client is None:
        async with httpx.AsyncClient(
            timeout=timeout, proxy=settings.proxy_url, trust_env=not bool(settings.proxy_url),
            follow_redirects=follow_redirects, event_hooks={"request": [check_request]},
        ) as owned:
            yield owned
        return

    hooks = client.event_hooks["request"]
    hooks.append(check_request)
    try:
        yield client
    finally:
        hooks.remove(check_request)
