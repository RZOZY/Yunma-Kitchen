"""Read the gateway's atomic Mihomo decision before each outbound RPC."""

from __future__ import annotations

import json
import math
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from aistudio_api.domain.errors import RequestError


def _gate_path() -> tuple[Path, bool]:
    root = os.getenv("EGG_DATA_DIR", "").strip()
    raw_api = os.getenv("AISTUDIO_DATA_DIR", "").strip()
    managed = bool(root or os.getenv("GATEWAY_PORT"))
    if root:
        data = Path(root)
    elif raw_api:
        api_dir = Path(raw_api)
        if api_dir.name == "aistudio":
            managed = True
            data = api_dir.parent
        else:
            data = api_dir
    else:
        data = Path(__file__).resolve().parents[5] / "data"
    path = data / "mihomo" / "egress_gate.json"
    return path, managed or (data / "mihomo" / "config.yaml").is_file() or path.is_file()


def egress_blocked() -> bool:
    path, managed = _gate_path()
    try:
        state = json.loads(path.read_bytes())
    except FileNotFoundError:
        return managed
    except (OSError, ValueError, RecursionError):
        return True
    if not isinstance(state, dict):
        return True
    verified = state.get("last_verified_at")
    until = state.get("valid_until")
    now = time.time()
    return not (
        state.get("decision") in ("allow", "grace")
        and state.get("blocked") is False
        and state.get("config_blocked") is False
        and type(verified) in (int, float)
        and type(until) in (int, float)
        and 0 < verified <= now <= until < math.inf
    )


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
