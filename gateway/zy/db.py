"""Unified SQLite persistence & quota/key/Discord/log engine for Yunma-Kitchen.

All persistent state lives under `<EGG_DATA_DIR>/gateway/egg_relay.db` (default `./data/gateway/egg_relay.db`)
so backup and VPS migration (Altare -> GitHub Student Pack DigitalOcean/Azure) is a single archive.
"""

from __future__ import annotations

import hashlib
import hmac
import random
from fnmatch import fnmatchcase
import math
import re
import json
import os
import secrets
import sqlite3
import threading
from collections import Counter
from contextlib import closing
import uuid
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .token_estimator import THRESHOLDS, thresholds
from ._db.capacity import CapacityMixin
from ._db.leases import LeaseMixin
from .peer_sync import PeerConfig, PeerSync
from .buckets import (
    DEFAULT_MODEL_BUCKETS,
    APPROVED_GOOGLE_MODELS,
    MODEL_RETIRED_MESSAGE,
    is_retired_ai_studio_model,
    LEGACY_BUCKET_TO_PG_ID,
    canonicalize_bucket_id,
    is_google_family_model,
    is_model_allowed,
    normalize_base_model,
    resolve_bucket,
)
from .lottery_engine import (
    DEFAULT_FALLBACK_DAILY_POOLS,
    DEFAULT_PENALTY_FACTOR,
    DEFAULT_PITY_MULTIPLIER,
    DEFAULT_POOL_SAFETY_RATIO,
    DEFAULT_WEIGHT_ALPHA,
    DEFAULT_WINDOW_MINUTES,
    DEFAULT_WINDOW_TIMES_BJT,
    FREEZE_PENALTY_STACKS,
    JUNK_STRIKE_LIMIT,
    WASTE_THRESHOLD_RATIO,
    WindowSlot,
    build_daily_schedule,
    compute_applicant_weight,
    estimate_bucket_win_probabilities,
    simulate_single_candidate_prob,
    title_badge,
    inspect_request_for_junk,
    run_weighted_bucket_draw,
)
from .rate_limit import SlidingWindowRateLimiter
from .time_utils import bjt_now, next_pt_midnight_ts, next_reset_bjt_hm, pt_date_key, quota_clock, seconds_until_pt_midnight
from .token_crypto import decrypt_secret, encrypt_secret
from .ua_security import (
    DEFAULT_UA_ALLOWLIST,
    DEFAULT_UA_DENYLIST,
    RiskInspectionResult,
    UAVerdict,
    VALID_UA_MODES,
    evaluate_user_agent,
    inspect_coding_and_client_risk,
    normalize_ua,
    parse_ua_patterns,
    serialize_ua_patterns,
)

from ._db.models import UNLIMITED, AccessDecision, QuotaReservation
from ._db.schema import SchemaMixin as _SchemaMixin
from ._db.layout_prefs import LayoutPrefsMixin
from ._db.logs_vps import LogsVpsMixin as _LogsVpsMixin
from ._db.admin_settings import AdminSettingsMixin as _AdminSettingsMixin
from ._db.catalog import CatalogMixin as _CatalogMixin
from ._db.standing import compute_user_state as compute_user_state
from ._db.users_keys import UsersKeysMixin as _UsersKeysMixin
from ._db.quota import QuotaMixin as _QuotaMixin
from ._db.lottery import LotteryMixin as _LotteryMixin

_REPO_ROOT = Path(__file__).resolve().parents[2]


def get_data_dir() -> Path:
    raw = (os.getenv("EGG_DATA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return _REPO_ROOT / "data"


def default_db_path() -> Path:
    raw = (os.getenv("GATEWAY_DB_PATH") or "").strip()
    if raw:
        return Path(raw)
    return get_data_dir() / "gateway" / "egg_relay.db"


def compute_key_id(api_key: str) -> str:
    raw = (api_key or "").strip()
    if not raw:
        return ""
    if not raw.startswith("sk-"):
        raw = "sk-" + raw
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def normalize_api_key(api_key: str) -> str:
    raw = (api_key or "").strip()
    if not raw:
        return ""
    return raw if raw.startswith("sk-") else f"sk-{raw}"


def mask_api_key(api_key: str) -> str:
    full = normalize_api_key(api_key)
    if len(full) <= 12:
        return "sk-****"
    return f"{full[:7]}****{full[-4:]}"


def _json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class ZyStore(
    CapacityMixin,
    LeaseMixin,
    _SchemaMixin,
    LayoutPrefsMixin,
    _LogsVpsMixin,
    _AdminSettingsMixin,
    _CatalogMixin,
    _UsersKeysMixin,
    _QuotaMixin,
    _LotteryMixin,
):
    """Thread-safe SQLite store with concurrency-safe quota reservations."""

    def __init__(self, db_path: str | Path | None = None, *, peer_config: PeerConfig | None = None,
                 data_dir: Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self._lock = threading.RLock()
        self._inflight: dict[tuple[str, str, str], int] = Counter()
        self._inflight_total: dict[tuple[str, str], int] = Counter()
        self._inflight_lifetime: dict[int, int] = Counter()
        self._inflight_grants_by_gen: dict[tuple[int, int], int] = Counter()
        self._live_reservations: dict[str, QuotaReservation] = {}
        self._matrix_refresher = None
        self._last_429_refresh = -math.inf
        self._matrix_task = None
        self._last_audited_pt_date: str = ""
        self._last_metrics_prune = -math.inf
        self.rpm_limiter = SlidingWindowRateLimiter(window_seconds=60.0)
        self.peer = PeerSync(self, data_dir or get_data_dir(), peer_config)
        self._init_db()
        self.peer.load_epoch()

    @property
    def _inflight_grants(self) -> Counter:
        c: Counter = Counter()
        for (gid, _gen), cost in self._inflight_grants_by_gen.items():
            if cost > 0:
                c[gid] += cost
        return c


_GLOBAL_STORE: ZyStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> ZyStore:
    global _GLOBAL_STORE
    with _STORE_LOCK:
        if _GLOBAL_STORE is None:
            _GLOBAL_STORE = ZyStore()
        return _GLOBAL_STORE


def reset_store_for_test(db_path: str | Path) -> ZyStore:
    global _GLOBAL_STORE
    with _STORE_LOCK:
        _GLOBAL_STORE = ZyStore(db_path)
        return _GLOBAL_STORE
