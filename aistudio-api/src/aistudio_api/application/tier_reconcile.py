"""Apply benefit evidence to the probed generation before notifying the scheduler."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.infrastructure.account.account_store import (
        AccountMeta,
        AccountStore,
    )


@dataclass(frozen=True)
class TierProbe:
    account_id: str
    cookie_id: str
    auth_user: str
    checked_at: float

    @classmethod
    def start(cls, account: AccountMeta) -> TierProbe:
        # AccountMeta is mutable. Never read generation or start time after awaiting.
        return cls(
            account.id, account.cookie_id or "", account.auth_user or "0", time.time()
        )

    def current(self, store: AccountStore) -> bool:
        account = store.get_account(self.account_id)
        return bool(
            account
            and (account.auth_user or "0") == self.auth_user
            and store.is_cookie_generation_current(self.account_id, self.cookie_id)
        )

    def apply(
        self,
        store: AccountStore,
        rotator: AccountRotator | None,
        tier: str | None,
    ) -> bool:
        if tier is None:
            return False
        committed = store.reconcile_account_tier(
            self.account_id,
            tier,
            expected_cookie_id=self.cookie_id,
            expected_auth_user=self.auth_user,
            checked_at=self.checked_at,
        )
        if committed is None:
            return False
        if rotator is not None:
            # This hook clears eligible model locks on upgrade and bumps state_version.
            rotator.record_tier_reconcile(
                self.account_id, *committed, checked_at=self.checked_at
            )
        return True
