"""Candidate filtering, dispatch strategies, cursors and Ultra spill leases."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fractions import Fraction

    from aistudio_api.infrastructure.account.account_store import AccountMeta

    from .rotator_models import AccountStats


class RotatorScoringMixin:
    def has_ultra_carbon_pressure(self, ultra_id: str | None = None) -> bool:
        """检查指定或全部 Ultra 账号上正在生成或等待名额的 4C 请求。"""
        from aistudio_api.application.account_orchestrator import (
            _queues,
            is_ultra_account,
        )

        return any(
            (ultra_id is None or account.id == ultra_id)
            and is_ultra_account(tier=account.tier)
            and (queue := _queues.get(account.id)) is not None
            and (queue.active_carbon > 0 or queue.waiting_carbon > 0)
            for account in self._store.list_accounts()
        )

    def reset_ultra_spill_epoch(self, norm_m: str) -> None:
        from . import account_rotator as _rot

        self._ultra_spill_epoch[norm_m] = self._ultra_spill_epoch.get(norm_m, 1) + 1
        self._ultra_spill_available_credit[norm_m] = _rot.Fraction(0)
        for lease in self._ultra_spill_leased.pop(norm_m, {}):
            self._ultra_spill_owner.pop(lease, None)
        self._ultra_spill_active[norm_m] = False

    def invalidate_ultra_spills(self) -> None:
        for norm_m in self._ultra_spill_epoch:
            self.reset_ultra_spill_epoch(norm_m)

    def _check_ultra_spill_day(self) -> None:
        from . import account_rotator as _rot

        current_la = _rot.get_pacific_date_key()
        if self._ultra_spill_pt_date != current_la:
            self.invalidate_ultra_spills()
            self._ultra_spill_pt_date = current_la

    def issue_pending_ultra_spill_lease(self, model: str, account_id: str) -> str:
        from . import account_rotator as _rot

        self._check_ultra_spill_day()
        norm_m = _rot.normalize_model_key(model) or "general"
        cur_epoch = self._ultra_spill_epoch.setdefault(norm_m, 1)
        lease_id = f"spill-{_rot.uuid.uuid4().hex[:16]}"
        self._ultra_spill_leased.setdefault(norm_m, {})[lease_id] = cur_epoch
        self._ultra_spill_owner[lease_id] = account_id
        _rot.logger.debug("签发 Ultra 溢出凭证: model=%s account=%s epoch=%d", norm_m, account_id, cur_epoch)
        return lease_id

    def is_ultra_spill_lease_valid(self, spill_lease_id: str) -> bool:
        self._check_ultra_spill_day()
        for norm_m, leases in self._ultra_spill_leased.items():
            if spill_lease_id in leases:
                return (
                    leases[spill_lease_id] == self._ultra_spill_epoch.get(norm_m, 1)
                    and self._ultra_spill_active.get(norm_m, False) is True
                )
        return False

    def confirm_ultra_spill(self, spill_lease_id: str) -> None:
        self._check_ultra_spill_day()
        self._ultra_spill_owner.pop(spill_lease_id, None)
        for leases in self._ultra_spill_leased.values():
            if leases.pop(spill_lease_id, None) is not None:
                return

    def cancel_ultra_spill(self, spill_lease_id: str) -> None:
        from . import account_rotator as _rot

        self._check_ultra_spill_day()
        self._ultra_spill_owner.pop(spill_lease_id, None)
        for norm_m, leases in self._ultra_spill_leased.items():
            issue_epoch = leases.pop(spill_lease_id, None)
            if issue_epoch is None:
                continue
            if issue_epoch == self._ultra_spill_epoch.get(norm_m, 1):
                self._ultra_spill_available_credit[norm_m] = (
                    self._ultra_spill_available_credit.get(norm_m, _rot.Fraction(0)) + _rot.Fraction(1)
                )
            return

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

        return model_discovery.is_model_allowed_for_tier(model, tier)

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

        from aistudio_api.infrastructure.account.cookie_parser import (
            normalize_benefit_tier,
        )

        allowed_tier_keys = (
            {normalize_benefit_tier(t).lower() for t in required_tiers}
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
            if (
                allowed_tier_keys
                and normalize_benefit_tier(account.tier).lower()
                not in allowed_tier_keys
            ):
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

    def _ultra_spill_pool_usage(
        self, norm_m: str, accounts: list[AccountMeta]
    ) -> tuple[Fraction, list[AccountMeta]]:
        """按各账号日限额加权计算双木桶消耗率，空池视作已耗尽。"""
        from . import account_rotator as _rot

        capacity = remaining = 0
        available = []
        for account in accounts:
            bucket = self.evaluate_account_model_bucket(account.id, norm_m, account.tier)
            capacity += max(0, bucket["daily_limit"])
            remaining += bucket["effective_remaining"]
            if bucket["effective_remaining"] > 0:
                available.append(account)
        used = _rot.Fraction(capacity - remaining, capacity) if capacity else _rot.Fraction(1)
        return used, available

    def _select_ultra_spill(
        self, norm_m: str, non_ultra: list[AccountMeta], ultra: list[AccountMeta]
    ) -> AccountMeta | None:
        """在选号锁内更新迟滞状态、累计精确信用并签发一次性凭证。"""
        from . import account_rotator as _rot

        from aistudio_api.application.account_orchestrator import (
            _queues,
            account_concurrency_limit,
        )
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_pool_capacity_settings,
        )

        self._ultra_spill_epoch.setdefault(norm_m, 1)
        if self.has_ultra_carbon_pressure():
            self.reset_ultra_spill_epoch(norm_m)
            return None

        pro_used, non_ultra_available = self._ultra_spill_pool_usage(norm_m, non_ultra)
        ultra_used, ultra_available = self._ultra_spill_pool_usage(norm_m, ultra)
        lead = pro_used - ultra_used
        limits = get_pool_capacity_settings()
        watermark = _rot.Fraction(str(limits["ultra_spill_pro_watermark"]))
        enter = _rot.Fraction(str(limits["ultra_spill_lead_enter"]))
        exit_lead = _rot.Fraction(str(limits["ultra_spill_lead_exit"]))
        if lead <= exit_lead:
            if self._ultra_spill_active.get(norm_m):
                self.reset_ultra_spill_epoch(norm_m)
        elif pro_used >= watermark and lead >= enter:
            self._ultra_spill_active[norm_m] = True

        def free_slots(account: AccountMeta) -> int:
            queue = _queues.get(account.id)
            active = max(self.get_in_flight(account.id), queue.active if queue else 0)
            pending = sum(owner == account.id for owner in self._ultra_spill_owner.values())
            return account_concurrency_limit(account_id=account.id, tier=account.tier) - active - pending

        headroom = [acc for acc in non_ultra_available if free_slots(acc) > 0]
        if not ultra_available:
            return None
        if not headroom:
            # Busy overflow or exhausted Pro daily quota uses no watermark credit.
            return next((acc for acc in ultra_available if free_slots(acc) > 0), None)
        if not self._ultra_spill_active.get(norm_m):
            return None

        credit = self._ultra_spill_available_credit.get(norm_m, _rot.Fraction(0))
        credit += _rot.Fraction(1, len(headroom) + 1)
        self._ultra_spill_available_credit[norm_m] = credit
        if credit < 1:
            return None

        for account in sorted(ultra_available, key=lambda acc: self.get_in_flight(acc.id)):
            if free_slots(account) <= 0:
                continue
            self._ultra_spill_available_credit[norm_m] -= _rot.Fraction(1)
            lease_id = self.issue_pending_ultra_spill_lease(norm_m, account.id)
            # 凭证只随本次派号结果返回，不能写入共享账号或持久化注册表。
            selected = _rot.replace(account)
            vars(selected)["spill_lease_id"] = lease_id
            return selected
        return None

    async def get_next_account(
        self,
        model: str | None = None,
        current_account_id: str | None = None,
        failed_account_id: str | None = None,
        required_tiers: tuple[str, ...] | list[str] | None = None,
        active_groups: tuple[str, ...] | list[str] | None = None,
        *,
        is_session_expired: bool = False,
        allow_ultra_spill: bool = False,
        excluded_ids: set[str] | None = None,
    ) -> AccountMeta | None:
        """通过硬性过滤与软配额打分挑选最佳就绪账号。"""
        from . import account_rotator as _rot

        from aistudio_api.application.account_orchestrator import (
            account_concurrency_limit,
            is_ultra_account,
        )
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
            resolve_tier_quota_limits,
        )

        async with self._lock:
            self._check_ultra_spill_day()
            candidates = self._get_eligible_candidates(
                model=model,
                required_tiers=required_tiers,
                active_groups=active_groups,
            )
            norm_m = _rot.normalize_model_key(model) or "general"
            if excluded_ids:
                candidates = [(a, s) for a, s in candidates if a.id not in excluded_ids]
            is_carbon = "carbon" in norm_m.lower()
            cfg = get_configured_rotator_settings()
            protect_ultra = bool(cfg.get("protect_ultra_tier", True))
            ultra: list[AccountMeta] = []
            if not is_carbon and protect_ultra:
                # 在任何单账号回退及常规调度前隔离 Ultra，只有凭证路径能选中它。
                ordinary = []
                for account, stats in candidates:
                    if is_ultra_account(tier=account.tier):
                        if account.id != failed_account_id:
                            ultra.append(account)
                    else:
                        ordinary.append((account, stats))
                candidates = ordinary

            valid_candidates = [
                (a, s) for a, s in candidates if a.id != failed_account_id
            ]
            if allow_ultra_spill and not is_carbon:
                selected = self._select_ultra_spill(
                    norm_m, [a for a, _ in valid_candidates], ultra
                )
                if selected is not None:
                    return selected
            if not valid_candidates:
                if is_session_expired or not candidates:
                    return None
                return candidates[0][0]

            strategy = str(cfg.get("strategy") or "per_model_round_robin").strip().lower()
            if not is_carbon and model and cfg.get("protect_ultra_tier", True):
                headroom = [
                    (acc, st)
                    for acc, st in valid_candidates
                    if self.get_in_flight(acc.id) < account_concurrency_limit(
                        account_id=acc.id, tier=acc.tier
                    )
                    and self.evaluate_account_model_bucket(
                        acc.id, norm_m, acc.tier
                    )["effective_remaining"] > 0
                ]
                if headroom:
                    valid_candidates = headroom

            # 分模型严格轮换：每个模型维护一个独立指针，指向「本次该用哪个号」。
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
                # 因为 ensure_active_account 只在 attempt==0 时调用本方法。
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
