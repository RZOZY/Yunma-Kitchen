"""Persistent account registry records and tier merge rules."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

from .benefit import BENEFIT_TIER_TO_NAME


@dataclass
class AccountMeta:
    """账号元数据。"""

    id: str
    name: str
    email: str | None
    created_at: str
    last_used: str | None = None
    auth_user: str = "0"
    cookie_id: str | None = None
    tier: str = "Free"
    tier_checked_at: float | None = None
    last_rotated_at: float | None = None
    enabled: bool = True
    group: str = "default"
    notes: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AccountMeta:
        raw_enabled = data.get("enabled")
        enabled = True if raw_enabled is None else bool(raw_enabled)
        raw_group = str(data.get("group") or "default").strip()
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or ""),
            email=str(data["email"]) if data.get("email") is not None else None,
            created_at=str(data.get("created_at") or ""),
            last_used=str(data["last_used"])
            if data.get("last_used") is not None
            else None,
            auth_user=str(data.get("auth_user") or "0"),
            cookie_id=str(data["cookie_id"])
            if data.get("cookie_id") is not None
            else None,
            tier=str(data.get("tier") or "Free"),
            tier_checked_at=float(str(data["tier_checked_at"]))
            if data.get("tier_checked_at") is not None
            else None,
            last_rotated_at=float(str(data["last_rotated_at"]))
            if data.get("last_rotated_at") is not None
            else None,
            enabled=enabled,
            group=raw_group or "default",
            notes=str(data.get("notes") or ""),
        )


@dataclass
class AccountPreset:
    """账号调度预设方案。"""

    id: str
    name: str
    description: str = ""
    action: str = "snapshot"
    account_ids: list[str] = field(default_factory=list)
    target_tiers: list[str] = field(default_factory=list)
    target_groups: list[str] = field(default_factory=list)
    is_system: bool = False
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> AccountPreset:
        raw_ids = data.get("account_ids")
        ids_list = [str(x) for x in raw_ids] if isinstance(raw_ids, list) else []
        raw_tiers = data.get("target_tiers")
        tiers_list = [str(x) for x in raw_tiers] if isinstance(raw_tiers, list) else []
        raw_groups = data.get("target_groups")
        groups_list = (
            [str(x) for x in raw_groups] if isinstance(raw_groups, list) else []
        )
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or "未命名预设"),
            description=str(data.get("description") or ""),
            action=str(data.get("action") or "snapshot"),
            account_ids=ids_list,
            target_tiers=tiers_list,
            target_groups=groups_list,
            is_system=bool(data.get("is_system")),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )


@dataclass
class Registry:
    """账号注册表。"""

    accounts: dict[str, AccountMeta]
    active_account_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "accounts": {k: v.to_dict() for k, v in self.accounts.items()},
            "active_account_id": self.active_account_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Registry:
        raw_accounts = data.get("accounts")
        accounts_dict: dict[str, object] = (
            raw_accounts if isinstance(raw_accounts, dict) else {}
        )
        accounts = {
            k: AccountMeta.from_dict(v)
            for k, v in accounts_dict.items()
            if isinstance(v, dict)
        }
        raw_active_id = data.get("active_account_id")
        return cls(
            accounts=accounts,
            active_account_id=str(raw_active_id) if raw_active_id is not None else None,
        )


def resolved_tier(previous: str, tier: str) -> str:
    # The benefit RPC cannot distinguish the two Ultra variants.
    return previous if previous == "Ultra_20X" and tier == "Ultra" else tier


def merge_meta_tier(account: AccountMeta, meta: dict[str, object]) -> bool:
    """Only a newer confirmation can displace a checked registry tier."""
    tier = meta.get("tier")
    if tier not in (*BENEFIT_TIER_TO_NAME.values(), "Ultra_20X"):
        return False
    if not same_generation(account, meta):
        return False
    stamp = meta.get("tier_checked_at")
    if stamp is None:
        if (
            account.tier_checked_at is not None
            or account.tier != "Free"
            or tier == "Free"
        ):
            return False
        checked = None
    else:
        checked = float(str(stamp))
        if not math.isfinite(checked) or checked < 0:
            return False
        if account.tier_checked_at is not None and checked <= account.tier_checked_at:
            return False
    account.tier = resolved_tier(account.tier, str(tier))
    account.tier_checked_at = checked
    return True


def same_generation(account: AccountMeta, meta: dict[str, object]) -> bool:
    return (
        "cookie_id" not in meta
        or (meta["cookie_id"] or "") == (account.cookie_id or "")
    ) and (
        "auth_user" not in meta or str(meta["auth_user"] or "0") == account.auth_user
    )
