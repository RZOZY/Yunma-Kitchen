from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

UNLIMITED = -1


@dataclass
class QuotaReservation:
    subject_id: str
    pt_date: str
    bucket_id: str
    key_row_id: int
    key_id: str
    key_name: str
    discord_id: str | None
    save_payload: bool
    allow_web_search: bool
    allowed_account_tiers: list[str]
    model: str
    used_before: int
    limit: int
    grant_id: int | None = None
    client_ua: str = ""
    client_ip: str = ""
    ua_flagged: bool = False
    committed: bool = False
    released: bool = False


@dataclass
class AccessDecision:
    allowed: bool
    status_code: int = 200
    error_type: str = ""
    message: str = ""
    retry_after: int = 0
    bucket_id: str = "other"
    used: int = 0
    limit: int = UNLIMITED
    ua_flagged: bool = False
    key_row: dict[str, Any] | None = None
    policy: dict[str, Any] = field(default_factory=dict)
    reservation: QuotaReservation | None = None
