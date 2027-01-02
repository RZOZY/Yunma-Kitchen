"""Share one strict entitlement check across simultaneous locks on a credential."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aistudio_api.infrastructure.account import cookie_parser
from aistudio_api.infrastructure.utils.logger import get_logger

from .tier_reconcile import TierProbe

if TYPE_CHECKING:
    from aistudio_api.infrastructure.gateway.session import SessionContext

    from .account_rotator import AccountRotator

logger = get_logger("model_lock_healing")
PROBE_TIMEOUT_SEC = 4.0


class ModelLockHealing:
    """One event-loop-owned flight per account and cookie generation in this pool."""

    def __init__(self) -> None:
        self._flights: dict[tuple[str, str], tuple[asyncio.Task[None], set[str]]] = {}

    async def heal(
        self, rotator: AccountRotator, aid: str, model: str, ctx: SessionContext,
    ) -> None:
        from .account_rotator import normalize_model_key

        account = rotator._store.get_account(aid)
        if account is None:
            return
        probe = TierProbe.start(account)
        if probe.cookie_id != (ctx.cookie_id or "") or probe.auth_user != (ctx.auth_user or "0"):
            return
        norm_m = normalize_model_key(model) or model
        if not rotator._tier_allowed(norm_m, account.tier):
            return
        key = (aid, probe.cookie_id)
        flight = self._flights.get(key)
        if flight is None or flight[0].done():
            models = {norm_m}
            task = asyncio.create_task(self._run(rotator, probe, dict(ctx.cookies), models))
            self._flights[key] = (task, models)

            def finished(done: asyncio.Task[None]) -> None:
                if key in self._flights and self._flights[key][0] is done:
                    del self._flights[key]

            task.add_done_callback(finished)
        else:
            task, models = flight
            models.add(norm_m)
        # A disconnected caller cannot cancel another request's check.
        await asyncio.shield(task)

    @staticmethod
    async def _run(
        rotator: AccountRotator, probe: TierProbe, cookies: dict[str, str], models: set[str],
    ) -> None:
        store, aid = rotator._store, probe.account_id
        tier = None
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_SEC):
                if not cookies:
                    path = store.get_auth_path_optional(aid)
                    if path:
                        cookies = cookie_parser.load_cookies_from_auth_file(path)
                result = await cookie_parser.probe_account_benefit_strict(
                    cookies, auth_user=probe.auth_user,
                )
                tier = result.confirmed_tier
        except Exception as exc:
            logger.warning("Benefit probe failed: account=%s (%s)", aid, type(exc).__name__)

        # No await between the generation check, persistence and per-model isolation.
        if not probe.current(store):
            return
        account = store.get_account(aid)
        if account is None or (account.tier_checked_at or 0) > probe.checked_at:
            return
        # A same-tier confirmation must also supersede older in-flight probes.
        if tier is not None:
            try:
                if not probe.apply(store, rotator, tier):
                    return
            except OSError:
                logger.exception("Could not persist tier for account=%s", aid)
                tier = None
        for model in models:
            if tier is None or rotator._tier_allowed(model, tier):
                reason = "probe_unknown" if tier is None else "model_locked"
                rotator.mark_model_locked(aid, model, reason)
