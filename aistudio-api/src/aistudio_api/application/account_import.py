"""Complete cookie imports and attach confirmed tiers to the new generations."""

from __future__ import annotations

import contextlib
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.application.account_service import AccountService
    from aistudio_api.infrastructure.account.account_store import AccountMeta


def save_imported_account(
    service: AccountService,
    rotator: AccountRotator | None,
    *,
    name: str,
    email: str | None,
    storage_state: dict[str, object],
    auth_user: str,
    cookie_id: str,
    tier: str,
    checked_at: float | None,
    account_id: str | None = None,
    sync_checked_at: float | None = None,
) -> AccountMeta:
    """Save a new credential generation and its evidence in one store operation."""
    account = service._store.save_account(
        name=name,
        email=email,
        storage_state=storage_state,
        account_id=account_id,
        auth_user=auth_user,
        cookie_id=cookie_id,
        tier=tier,
        tier_checked_at=checked_at,
        sync_checked_at=sync_checked_at,
        on_tier_reconcile=rotator.record_tier_reconcile if rotator else None,
    )
    if rotator:
        rotator.add_account(account.id)
        if account.cookie_id == cookie_id:
            rotator.clear_cooldown(account.id, clear_auth_flags=True)
    return account


def save_probed_accounts(service, rotator, probed, storage_state, *, prefix, cookie_id):
    # Even inconclusive siblings share the batch's cookie snapshot.
    stamps = (row.get("tier_checked_at") for row in probed)
    batch_checked_at = min(
        (t for t in stamps if t is not None and math.isfinite(t) and t >= 0),
        default=None,
    )
    if batch_checked_at is None:
        # Legacy discovery and inconclusive batches have no confirmation timestamps.
        accounts = service.batch_import_accounts(
            probed_list=probed,
            storage_state=storage_state,
            prefix=prefix,
            cookie_id=cookie_id,
        )
        if rotator:
            for account in accounts:
                rotator.add_account(account.id)
                rotator.clear_cooldown(account.id, clear_auth_flags=True)
        return accounts

    accounts = []
    for row in probed:
        user = str(row.get("auth_user") or "0")
        name = f"{prefix} (u/{user})" if len(probed) > 1 or user != "0" else prefix
        accounts.append(
            save_imported_account(
                service,
                rotator,
                name=name,
                email=row.get("email"),
                storage_state=storage_state,
                auth_user=user,
                cookie_id=cookie_id,
                tier=row.get("tier") or "Free",
                checked_at=row.get("tier_checked_at"),
                sync_checked_at=batch_checked_at if len(probed) > 1 else None,
            )
        )
    if accounts and not service.get_active_account():
        service.set_active_account(accounts[0].id)
    return accounts


async def finish_import(service, state, accounts, had_active, *, select=False):
    from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

    active = service.get_active_account()
    target = active if had_active else next(iter(accounts), None)
    if target and any(a.id == target.id for a in accounts):
        if select:
            service.set_active_account(target.id)
        client_obj = getattr(state, "client", None)
        if client_obj and client_obj.session is not None:
            await service.activate_account(target.id, client_obj.session)
    with contextlib.suppress(OSError):
        prune_orphan_waa_workers()
