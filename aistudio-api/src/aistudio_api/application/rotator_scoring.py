"""Eligibility, lane admission and two-dimensional water filling."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .gggateway_catalog import capacity_tier
from .rotator_models import CARBON, LANE_LIMIT, NoEligibleAccount, QuotaExhausted

if TYPE_CHECKING:
    from aistudio_api.infrastructure.account.account_store import AccountMeta

    from .rotator_matrix import WaterBalance
    from .gggateway_catalog import capacity_tier
from .rotator_models import AccountStats


def waterfilling_utility(
    balance: WaterBalance, w_plus: int, load: int, *,
    large: int = 120_000, alpha: float = 0.35, beta: float = 0.25, gamma: float = 0.40,
) -> float:
    post = balance.after(1, w_plus)
    delta_h = balance.height - post.height
    delta_l = balance.envelope(large) - post.envelope(large)
    return (
        post.height
        - alpha * max(0.0, delta_h - 1)
        - beta * max(0, delta_l - int(w_plus >= large))
        - gamma * load / LANE_LIMIT
    )


class RotatorScoringMixin:
    def is_account_available(self, account_id: str, model: str | None = None) -> bool:
        """检查指定账号在特定模型下是否可用（遵循使能开关、ACL、登录态与真 429 冷却）。"""
        from . import account_rotator as _rot

        account = self._store.get_account(account_id)
        if self.region_emergency_stop or not account or not account.enabled:
            return False
        if model and not self._tier_allowed(model, account.tier):
            return False
        stats = self.get_account_stats(account_id)
        if not (stats and stats.is_available(model)):
            return False

        if model:
            try:
                from aistudio_api.application import account_acl

                base = _rot.normalize_model_key(model) or ""
                if base and account_acl.load() and not account_acl.is_allowed(account_id, base):
                    # 仅当至少存在一个同样可用的账号被 ACL 放行时才拒绝；全池被阻断时保持回退一致
                    for other in self._store.list_accounts():
                        if not other.enabled or other.id == account_id:
                            continue
                        other_stats = self.get_account_stats(other.id)
                        if (
                            other_stats
                            and other_stats.is_available(model)
                            and account_acl.is_allowed(other.id, base)
                        ):
                            return False
            except Exception:  # noqa: BLE001
                pass
        return True

    @staticmethod
    def _tier_allowed(model: str, tier: str) -> bool:
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        return model_discovery.is_model_allowed_for_tier(model, capacity_tier(tier))

    def _get_eligible_candidates(
        self,
        model: str | None = None,
        required_tiers: tuple[str, ...] | list[str] | None = None,
        active_groups: tuple[str, ...] | list[str] | None = None,
    ) -> list[tuple[AccountMeta, AccountStats]]:
        """过滤可用账号候选（使能开关、登录态、分组、订阅准入、429 冷却）。"""
        from . import account_rotator as _rot

        if self.region_emergency_stop:
            return []
        accounts = self._store.list_accounts()
        candidates: list[tuple[AccountMeta, AccountStats]] = []

        allowed_tier_keys = (
            {capacity_tier(t) for t in required_tiers}
            if required_tiers
            else set()
        )
        for account in accounts:
            # 1. 主开关门禁
            if not account.enabled or (model and not self._tier_allowed(model, account.tier)):
                continue
            # 2. 业务分组过滤
            if active_groups and account.group not in active_groups:
                continue
            # 3. 目标模型显式要求订阅过滤 (如 Pro/Ultra 抢切)
            if allowed_tier_keys and capacity_tier(account.tier) not in allowed_tier_keys:
                continue
            stats = self._stats.setdefault(
                account.id, _rot.AccountStats(account_id=account.id)
            )
            # 4. 登录态与真 429 冷却检查
            if not stats.is_available(model):
                continue

            candidates.append((account, stats))

        # 5. 账号 × 模型 ACL：**过滤后为空就回退**，避免用户误配置把整池清空
        if model and candidates:
            try:
                from aistudio_api.application import account_acl

                _base = _rot.normalize_model_key(model) or ""
                if _base:
                    acl_cfg = account_acl.load()
                    if acl_cfg:
                        allowed = [
                            (acc, st)
                            for acc, st in candidates
                            if account_acl.is_allowed(acc.id, _base)
                        ]
                        if allowed:
                            candidates = allowed
                        elif acl_cfg:
                            _rot.logger.warning(
                                "账号模型 ACL 过滤后无可用候选，本次忽略 ACL: model=%s",
                                _base,
                            )
            except Exception:  # noqa: BLE001
                pass

        return candidates

    def _score_candidate(
        self,
        account: AccountMeta,
        stats: AccountStats,
        model: str | None,
        current_account_id: str | None,
    ) -> float:
        """评估候选账号权重，综合考虑配额使用率、订阅层级、错误历史与空闲时间，选择成本最低的可用账号。"""
        from . import account_rotator as _rot

        from aistudio_api.infrastructure.gateway.model_defaults import (
            resolve_tier_quota_limits,
        )

        limits = resolve_tier_quota_limits(account.tier, model)
        m_stats = stats.get_model_daily(model)
        req_today = m_stats.requests

        # 1. 配额消耗比 (请求次数与 Token 数取最大消耗比，超额不禁用，仅增加成本分)
        req_exhaustion = req_today / max(1, limits.daily_limit)
        tok_exhaustion = (
            (m_stats.total_tokens / limits.daily_token_limit)
            if limits.daily_token_limit and limits.daily_token_limit > 0
            else 0.0
        )
        exhaustion_rate = max(req_exhaustion, tok_exhaustion)
        # 2. 调度配置与加权读取 (严格由 config.yaml 驱动，禁止硬编码与 fallback)
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
        )

        rot_cfg = get_configured_rotator_settings()
        raw_weights = rot_cfg["tier_weights"]
        if not isinstance(raw_weights, dict):
            raise RuntimeError("rotator 配置缺少 tier_weights 配置块")
        tier_clean = (account.tier or "Free").strip()
        matched_weight = None
        for k, v in raw_weights.items():
            if str(k).lower() == tier_clean.lower():
                matched_weight = float(str(v))
                break
        if matched_weight is None:
            matched_weight = float(str(raw_weights.get("Free", 0.0)))
        tier_weight = matched_weight

        strategy = str(rot_cfg.get("strategy") or "sticky").strip().lower()
        bonus_val = float(str(rot_cfg["stickiness_bonus"]))
        stick_threshold = float(str(rot_cfg["stickiness_threshold"]))
        drip_val = float(str(rot_cfg["drip_penalty"]))

        # 3. 黏性奖励：若启用 sticky 策略且当前账号为活跃账号且未超设定配额阈值，给予减分奖励
        stickiness_bonus = (
            -bonus_val
            if (
                strategy == "sticky"
                and account.id == current_account_id
                and exhaustion_rate < stick_threshold
            )
            else 0.0
        )
        drip_penalty = drip_val if m_stats.drip_mode else 0.0

        # 5. 错误与空闲时间
        now = _rot.time.time()
        idle_minutes = max(0.0, (now - stats.last_used) / 60.0)

        # 综合成本分：得分越低越优先选派
        return (
            (exhaustion_rate * 1000.0)
            + (tier_weight * 150.0)
            + (req_today * 5.0)
            + (stats.auth_errors * 200.0)
            + (stats.total_errors * 20.0)
            + drip_penalty
            + stickiness_bonus
            - min(100.0, idle_minutes * 0.5)
        )

    def _carbon_dual_counts(self, eligible_ultras: int) -> tuple[int, int]:
        # Physical lanes remain occupied even if their owner just entered cooldown.
        return sum(n >= 2 for n in self._carbon_in_flight.values()), eligible_ultras // 2

    def _lane_candidates(
        self, candidates: list[tuple[AccountMeta, AccountStats]], norm_m: str,
    ) -> list[tuple[AccountMeta, AccountStats]]:
        if norm_m != CARBON:
            return [
                (a, st) for a, st in candidates
                if self.get_in_flight(a.id) < LANE_LIMIT and (
                    capacity_tier(a.tier) != "ultra"
                    or self.get_in_flight(a.id) - self._carbon_in_flight.get(a.id, 0) < 2
                )
            ]

        ultras = [(a, st) for a, st in candidates if capacity_tier(a.tier) == "ultra"]
        x = self._carbon_in_flight
        first = [(a, st) for a, st in ultras if not x.get(a.id)]
        if first:
            return [(a, st) for a, st in first if self.get_in_flight(a.id) < LANE_LIMIT]
        dual_active, dual_max = self._carbon_dual_counts(len(ultras))
        if dual_active >= dual_max:
            return []
        return [
            (a, st) for a, st in ultras
            if x.get(a.id) == 1 and self.get_in_flight(a.id) < LANE_LIMIT
        ]

    def _select_attempt(
        self, norm_m: str, pt_date: str, w_plus: int, preferred_account_id: str | None,
        required_tiers: tuple[str, ...] | None, excluded_ids: set[str] | None,
        target_account_id: str | None = None,
    ) -> AccountMeta | None:
        """Return None only if releasing an outstanding attempt could help."""
        candidates = [
            (a, st) for a, st in self._get_eligible_candidates(norm_m, required_tiers)
            if (not excluded_ids or a.id not in excluded_ids)
            and (not st.auth_unverified or a.id in (preferred_account_id, target_account_id))
        ]
        if not candidates or (target_account_id and not any(a.id == target_account_id for a, _ in candidates)):
            raise NoEligibleAccount
        balances = {}
        can_fit = False
        for a, _ in candidates:
            settled, current, _ = self._balances(a.id, norm_m, a.tier, pt_date)
            if not target_account_id or a.id == target_account_id:
                can_fit |= settled.fits(w_plus)
            if current.fits(w_plus):
                balances[a.id] = current
        if not can_fit:
            raise QuotaExhausted

        ready = self._lane_candidates([(a, st) for a, st in candidates if a.id in balances], norm_m)
        if target_account_id:
            ready = [(a, st) for a, st in ready if a.id == target_account_id]
        if not ready:
            return None
        # A signer retry may prefer its original credentials only after admission.
        for a, _ in ready:
            if a.id == preferred_account_id:
                return a
        return self._choose(ready, norm_m, None, balances, w_plus)

    async def get_next_account(
        self,
        model: str | None = None,
        current_account_id: str | None = None,
        failed_account_id: str | None = None,
        required_tiers: tuple[str, ...] | list[str] | None = None,
        active_groups: tuple[str, ...] | list[str] | None = None,
        *,
        is_session_expired: bool = False,
        excluded_ids: set[str] | None = None,
        w_plus: int = 0,
    ) -> AccountMeta | None:
        """Non-owning selection for session switching and non-generation RPCs."""
        from . import account_rotator as _rot

        async with self._lock:
            candidates = [
                (a, st) for a, st in self._get_eligible_candidates(model, required_tiers, active_groups)
                if not excluded_ids or a.id not in excluded_ids
            ]
            valid = [(a, st) for a, st in candidates if a.id != failed_account_id]
            if not valid:
                return candidates[0][0] if candidates and not is_session_expired else None
            norm_m = _rot.normalize_model_key(model) or "general"
            day = _rot.get_pacific_date_key()
            balances = {a.id: self._balances(a.id, norm_m, a.tier, day)[1] for a, _ in valid}
            fitting = [(a, st) for a, st in valid if balances[a.id].fits(w_plus)]
            ready = self._lane_candidates(fitting, norm_m)
            return self._choose(ready or fitting or valid, model, current_account_id, balances, w_plus)

    def _choose(
        self, valid_candidates: list[tuple[AccountMeta, AccountStats]], model: str | None,
        current_account_id: str | None, balances: dict[str, WaterBalance], w_plus: int,
    ) -> AccountMeta:
        from . import account_rotator as _rot
        from .account_orchestrator import account_concurrency_limit
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings, resolve_tier_quota_limits,
        )

        cfg = get_configured_rotator_settings()
        strategy = str(cfg.get("strategy") or "waterfilling_2d").strip().lower()
        if strategy == "waterfilling_2d":
            norm_m = _rot.normalize_model_key(model) or "general"
            drip_penalty = float(str(cfg.get("drip_penalty", 500.0)))

            def priority(item: tuple[AccountMeta, AccountStats]) -> tuple[float, int, float, str]:
                acc, stats = item
                row = stats.daily_models.get(norm_m)
                # Every pending signer or stagger sleeper already owns a physical lane.
                load = self.get_in_flight(acc.id)
                score = waterfilling_utility(balances[acc.id], w_plus, load)
                if row and row.drip_mode:
                    score -= drip_penalty
                if row and row.cooldown_until:
                    score -= max(0.0, row.cooldown_until - _rot.time.time())
                return -score, load, row.last_used if row else 0.0, acc.id

            return min(valid_candidates, key=priority)[0]

        if strategy in {"quota_balanced", "balanced"}:

            def _balanced_key(item: tuple[AccountMeta, AccountStats]) -> tuple[float, int, float, int, str]:
                acc, st = item
                m_st = st.get_model_daily(model)
                lim = resolve_tier_quota_limits(acc.tier, model)
                req_ratio = m_st.billable_used / max(1, lim.daily_limit)
                tok_ratio = (
                    (m_st.total_tokens / lim.daily_token_limit)
                    if lim.daily_token_limit and lim.daily_token_limit > 0
                    else 0.0
                )
                used_ratio = max(req_ratio, tok_ratio)
                in_flight = self._in_flight.get(acc.id, 0)
                penalty = (
                    (0.50 if m_st.drip_mode else 0.0)
                    + (st.auth_errors * 0.20)
                    + (m_st.errors * 0.05)
                    + (in_flight * 0.12)
                )
                return (
                    round(used_ratio + penalty, 6),
                    in_flight,
                    float(m_st.last_used),
                    int(m_st.requests),
                    acc.id,
                )

            best_account, _ = min(valid_candidates, key=_balanced_key)
            if current_account_id and best_account.id != current_account_id:
                _rot.logger.info(
                    "按模型额度比例均衡调度: %s -> %s (tier=%s), model=%s",
                    current_account_id,
                    best_account.id,
                    best_account.tier,
                    model,
                )
            return best_account

        if strategy in {"least_used", "least_used_per_model"}:
            def _least_used_key(item: tuple[AccountMeta, AccountStats]) -> tuple[int, int, float, str]:
                acc, st = item
                m_st = st.get_model_daily(model)
                return (
                    1 if m_st.drip_mode else 0,
                    int(m_st.requests),
                    float(m_st.last_used),
                    acc.id,
                )

            best_account, _ = min(valid_candidates, key=_least_used_key)
            return best_account

        if strategy in {
            "round_robin",
            "round-robin",
            "rr",
            "per_model_round_robin",
        }:
            key = _rot.normalize_model_key(model) or "general"
            by_id = {a.id: a for a, _ in valid_candidates}
            # 池顺序按账号 id 稳定排序，避免每次顺序漂移
            pool = sorted(by_id)
            # 记录本次实际使用的池，advance 时按同一顺序推进，避免和全量池错位
            self._model_pool[key] = pool
            cursor = self._model_cursor.get(key)

            # Resume at the next sorted ID if the cursor account became unavailable.
            start = next((n for n, aid in enumerate(pool) if aid >= (cursor or "")), 0)
            ordered = pool[start:] + pool[:start]
            chosen_id = next((
                aid for aid in ordered if self.get_in_flight(aid) <
                account_concurrency_limit(account_id=aid, tier=by_id[aid].tier)
            ), None)
            if chosen_id is None:
                chosen_id = min(ordered, key=self.get_in_flight)
            chosen = by_id[chosen_id]

            # 派号即推进：不依赖 success 事件（历史上有 success 被世代检查丢弃，
            # 导致指针永远不动、同一模型死磕同一个号）。每次派号只推进一次，
            next_id = pool[(pool.index(chosen.id) + 1) % len(pool)]
            self._model_cursor[key] = next_id
            _rot.logger.info(
                "分模型轮换: model=%s 派给 %s → 下次 %s",
                key,
                chosen.id,
                next_id,
            )
            return chosen

        # 多维软打分选优
        best_account, _ = min(
            valid_candidates,
            key=lambda item: self._score_candidate(
                item[0], item[1], model, current_account_id
            ),
        )
        if current_account_id and best_account.id != current_account_id:
            _rot.logger.debug(
                "调度选中候选账号: %s -> %s, model=%s, tier=%s",
                current_account_id,
                best_account.id,
                model,
                best_account.tier,
            )
        return best_account

    def advance_model_cursor(self, model: str | None, account_id: str) -> None:
        """把「该模型」的号池指针移到下一个账号（只影响这一个模型）。

        派号时已经自动推进。仅供显式调整内存指针，不持久化。

        池顺序优先取 `_model_pool`（get_next_account 本次实际使用的、已按
        tier/分组过滤的池），避免用全量账号池推进导致指针落到该模型不可用的号上。
        """
        from . import account_rotator as _rot

        key = _rot.normalize_model_key(model) or "general"
        all_ids = sorted(
            a.id for a in self._store.list_accounts() if getattr(a, "enabled", True)
        )
        pool = self._model_pool.get(key) or []
        # 缓存的池若已失效（账号被删/禁用），回退到全量池
        if not pool or any(pid not in all_ids for pid in pool):
            pool = all_ids
        if not pool:
            return
        if account_id in pool:
            nxt = pool[(pool.index(account_id) + 1) % len(pool)]
        else:
            nxt = pool[0]
        previous = self._model_cursor.get(key)
        self._model_cursor[key] = nxt
        if previous != nxt:
            _rot.logger.info(
                "分模型轮换推进: model=%s, 用 %s → 下次 %s", model, account_id, nxt
            )

    def get_model_cursor(self, model: str | None) -> str | None:
        from . import account_rotator as _rot

        return self._model_cursor.get(_rot.normalize_model_key(model) or "general")

    def get_all_model_cursors(self) -> dict[str, str]:
        """返回 {模型: 下次该用的账号 id}，供控制台展示。"""
        return dict(self._model_cursor)
