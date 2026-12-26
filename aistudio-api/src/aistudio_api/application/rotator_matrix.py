"""Per-model quota accounting and account snapshots for the rotator."""

from __future__ import annotations


class RotatorMatrixMixin:
    def evaluate_account_model_bucket(
        self, account_id: str, model: str, tier: str
    ) -> dict[str, int | bool]:
        """按美西当日的次数和 token 双重限制，分别计算结算和预占后的余量。"""
        from . import account_rotator as _rot

        from aistudio_api.infrastructure.gateway.model_defaults import (
            resolve_tier_quota_limits,
        )

        norm_m = _rot.normalize_model_key(model) or "general"
        current_la = _rot.get_pacific_date_key()
        key = (current_la, account_id, norm_m)
        inflight_reqs = self._model_inflight_reqs.get(key, 0)
        inflight_toks = self._model_inflight_toks.get(key, 0)
        limits = resolve_tier_quota_limits(tier, norm_m)
        daily_lim = limits.daily_limit
        tok_lim = limits.daily_token_limit or 0
        bm = max(1, tok_lim // daily_lim) if daily_lim > 0 and tok_lim > 0 else 0

        st = self.get_account_stats(account_id)
        if st is not None:
            st._check_date_reset(current_la)
        row = st.daily_models.get(norm_m) if st else None
        billable_used = row.billable_used if row else 0
        tok_used = row.total_tokens if row else 0
        available = (
            st is not None
            and self.is_account_available(account_id, norm_m)
            and not (st.auth_errors and st.last_auth_error >= st.last_auth_verified_at)
        )
        settled_effective_remaining = 0
        effective_remaining = 0
        if (available and daily_lim > billable_used
                and (tok_lim <= 0 or tok_used < tok_lim)):
            settled_effective_remaining = max(0, daily_lim - billable_used)
            effective_remaining = max(0, daily_lim - billable_used - inflight_reqs)
            if tok_lim > 0:
                settled_effective_remaining = min(
                    settled_effective_remaining, max(0, (tok_lim - tok_used) // bm)
                )
                effective_remaining = min(
                    effective_remaining, max(0, (tok_lim - tok_used - inflight_toks) // bm)
                )
        return {
            "available": available,
            "daily_limit": daily_lim,
            "token_limit": tok_lim,
            "billable_used": billable_used,
            "tokens_used": tok_used,
            "inflight_reqs": inflight_reqs,
            "inflight_toks": inflight_toks,
            "benchmark_tokens": bm,
            "settled_effective_remaining": settled_effective_remaining,
            "effective_remaining": effective_remaining,
        }

    def get_all_stats(self) -> dict[str, object]:
        # Keep the historical direct account-id lookup.
        return {**self.get_account_rows(), **self.region_status()}

    def get_rotation_snapshot(self) -> dict[str, object]:
        return {"accounts": self.get_account_rows(), **self.region_status()}

    def get_account_rows(self) -> dict[str, dict[str, object]]:
        """获取所有账号的运行透视与配额状态。"""
        from . import account_rotator as _rot

        from aistudio_api.infrastructure.gateway.model_defaults import (
            resolve_tier_quota_limits,
        )

        result: dict[str, dict[str, object]] = {}
        current_la = _rot.get_pacific_date_key()

        for account in self._store.list_accounts():
            stats = self._stats.get(account.id, _rot.AccountStats(account_id=account.id))
            stats._check_date_reset(current_la)
            tier_str = getattr(account, "tier", "Free") or "Free"

            today_models_data: dict[str, dict[str, object]] = {}
            model_cooldowns_dict: dict[str, dict[str, object]] = {}
            now = _rot.time.time()
            remaining = max(0.0, stats.restricted_until - now)
            today_total_requests = 0
            today_total_tokens = 0

            for m_key, m_stats in stats.daily_models.items():
                today_total_requests += m_stats.requests
                today_total_tokens += m_stats.total_tokens
                limits = resolve_tier_quota_limits(tier_str, m_key)
                quota = limits.daily_limit
                token_quota = limits.daily_token_limit
                req_pct = round((m_stats.requests / max(1, quota)) * 100, 1)
                tok_pct = (
                    round((m_stats.total_tokens / token_quota) * 100, 1)
                    if token_quota and token_quota > 0
                    else 0.0
                )
                used_pct = max(req_pct, tok_pct)
                rem_cd = max(0, _rot.math.ceil(m_stats.cooldown_until - now))
                if rem_cd:
                    remaining = max(remaining, rem_cd)
                    model_cooldowns_dict[m_key] = {
                        "cooldown_remaining": rem_cd,
                        "cooldown_until": m_stats.cooldown_until,
                        "resets_at": _rot.datetime.fromtimestamp(m_stats.cooldown_until, _rot.UTC).isoformat(),
                        "drip_mode": m_stats.drip_mode,
                    }

                today_models_data[m_key] = {
                    "requests": m_stats.requests,
                    "success": m_stats.success,
                    "rate_limited": m_stats.rate_limited,
                    "errors": m_stats.errors,
                    "prompt_tokens": m_stats.prompt_tokens,
                    "completion_tokens": m_stats.completion_tokens,
                    "reasoning_tokens": m_stats.reasoning_tokens,
                    "cached_tokens": m_stats.cached_tokens,
                    "total_tokens": m_stats.total_tokens,
                    "configured_quota": quota,
                    "configured_token_quota": token_quota,
                    "quota_used_percent": used_pct,
                    "token_quota_used_percent": tok_pct,
                    "cooldown_remaining": rem_cd,
                    "drip_mode": m_stats.drip_mode,
                    "is_available": account.enabled and not self.region_emergency_stop
                    and stats.is_available(m_key) and self._tier_allowed(m_key, tier_str),
                }
            health = "healthy"
            if not account.enabled:
                health = "disabled"
            elif self.region_emergency_stop:
                health = "region_blocked"
            elif stats.verification_required:
                health = "verification_required"
            elif stats.session_expired:
                health = "session_expired"
            elif stats.restricted_until > now:
                health = "restricted"
            elif model_cooldowns_dict:
                health = "cooldown"
            result[account.id] = {
                "health_state": health,
                "verification_required": stats.verification_required,
                "verification_reason": stats.verification_reason,
                "verification_required_at": stats.verification_required_at,
                "in_flight": self.get_in_flight(account.id),
                "name": account.name,
                "email": account.email,
                "auth_user": account.auth_user,
                "tier": tier_str,
                "enabled": account.enabled,
                "group": account.group,
                "notes": account.notes,
                "restricted_remaining": max(0, int(stats.restricted_until - _rot.time.time()))
                if stats.restricted_until > _rot.time.time()
                else 0,
                "restricted_reason": stats.restricted_reason,
                "requests": stats.total_requests,
                "success": stats.total_success,
                "rate_limited": stats.total_rate_limited,
                "errors": stats.total_errors,
                "today_total_requests": today_total_requests,
                "today_total_tokens": today_total_tokens,
                "last_used": (
                    _rot.datetime.fromtimestamp(stats.last_used, tz=_rot.UTC).isoformat()
                    if stats.last_used
                    else None
                ),
                "last_rate_limited": (
                    _rot.datetime.fromtimestamp(stats.last_rate_limited, tz=_rot.UTC).isoformat()
                    if stats.last_rate_limited
                    else None
                ),
                "is_available": account.enabled and not self.region_emergency_stop and stats.is_available(),
                "session_expired": stats.session_expired,
                "session_expired_reason": stats.session_expired_reason,
                "last_auth_verified_at": stats.last_auth_verified_at,
                "last_success_ts": stats.last_success_ts,
                "auth_errors": stats.auth_errors,
                "cooldown_remaining": _rot.math.ceil(remaining),
                "model_cooldowns": model_cooldowns_dict,
                "today_models": today_models_data,
                # 保持前端现有组件向下读取容错
                "model_requests": {
                    m: s.requests for m, s in stats.daily_models.items()
                },
                "model_rate_limited": {
                    m: s.rate_limited for m, s in stats.daily_models.items()
                },
                "model_drip_mode": {
                    m: s.drip_mode for m, s in stats.daily_models.items()
                },
            }
        return result

    def get_quota_matrix(self, models: list[str] | None = None) -> dict[str, object]:
        """生成「账号 × 全系列模型」实时配额效用矩阵（含次数上限、Token 上限与订阅档位准入）。"""
        from . import account_rotator as _rot

        from aistudio_api.infrastructure.account.cookie_parser import (
            normalize_benefit_tier,
        )
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
            get_configured_tier_quotas,
        )
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        rot_cfg = get_configured_rotator_settings()
        strategy = str(rot_cfg.get("strategy") or "per_model_round_robin").strip().lower()
        current_la = _rot.get_pacific_date_key()
        now = _rot.time.time()

        from aistudio_api.application.gggateway_catalog import (
            GGGATEWAY_BASE_MODELS,
            canonical_upstream_model,
        )

        catalog = [
            (spec.upstream_model, spec.pg_id, spec.min_tier)
            for spec in GGGATEWAY_BASE_MODELS
        ]
        default_models = [c[0] for c in catalog]
        label_map = {c[0]: c[1] for c in catalog}
        req_tier_map = {c[0]: c[2] for c in catalog}

        # Enrich required tiers dynamically from live model_discovery when available
        for m_id in list(default_models):
            try:
                disc_req = model_discovery.get_required_tier(m_id)
                if disc_req:
                    req_tier_map[m_id] = disc_req
            except Exception:
                pass

        requested = {canonical_upstream_model(m) for m in models or []}
        observed = [m for m in default_models if not models or m in requested]

        def _tier_allows(model_name: str, tier_str: str) -> tuple[bool, str]:
            norm_tier = normalize_benefit_tier(tier_str).lower()
            try:
                allowed_by_disc = model_discovery.is_model_allowed_for_tier(model_name, tier_str)
            except Exception:
                allowed_by_disc = True
            req_t = req_tier_map.get(model_name, "")
            if not req_t:
                try:
                    req_t = model_discovery.get_required_tier(model_name) or "Free"
                except Exception:
                    req_t = "Free"
            if req_t == "Ultra" and norm_tier not in ("ultra", "ultra_20x"):
                return False, "Ultra"
            if req_t == "Pro" and norm_tier not in ("pro", "ultra", "ultra_20x"):
                return False, "Pro"
            return bool(allowed_by_disc), req_t or "Free"

        rows: list[dict[str, object]] = []
        pool_totals: dict[str, dict[str, object]] = {
            m: {
                "label": label_map.get(m, m),
                "required_tier": req_tier_map.get(m, "Free"),
                "used": 0,
                "limit": 0,
                "remaining": 0,
                "tokens_used": 0,
                "token_limit": 0,
                "available_accounts": 0,
                "cooling_accounts": 0,
                "eligible_accounts": 0,
                "billable_used": 0,
                "settled_effective_remaining": 0,
                "effective_remaining": 0,
                "inflight_reqs": 0,
                "inflight_toks": 0,
                "min_benchmark_tokens": 0,
                "tokens_remaining": 0,
                "daily_exhausted_accounts": 0,
            }
            for m in observed
        }

        for acc in self._store.list_accounts():
            st = self._stats.get(acc.id, _rot.AccountStats(account_id=acc.id))
            st._check_date_reset(current_la)
            tier_str = getattr(acc, "tier", "Free") or "Free"
            cells: dict[str, dict[str, object]] = {}
            for m in observed:
                norm_m = _rot.normalize_model_key(m) or m
                m_st = st.daily_models.get(norm_m)
                supported, req_tier = _tier_allows(norm_m, tier_str)
                bucket = self.evaluate_account_model_bucket(acc.id, norm_m, tier_str)
                used = int(bucket["billable_used"])
                tok_used = int(bucket["tokens_used"])
                daily_lim = int(bucket["daily_limit"]) if supported else 0
                tok_lim = int(bucket["token_limit"]) if supported else 0
                rem = max(0, daily_lim - used)
                rem_pct = round((rem / max(1, daily_lim)) * 100.0, 1) if supported else 0.0
                tok_rem_pct = (
                    round((max(0, tok_lim - tok_used) / max(1, tok_lim)) * 100.0, 1)
                    if (supported and tok_lim > 0)
                    else None
                )
                cd_rem = max(0, _rot.math.ceil(st._model_cooldown_until(norm_m) - now))
                acc_avail = bool(supported and bucket["available"])
                if not acc_avail:
                    bucket["settled_effective_remaining"] = bucket["effective_remaining"] = 0
                cells[m] = {
                    **bucket,
                    "daily_limit": daily_lim,
                    "cooldown_reason": m_st.cooldown_reason if m_st and cd_rem else "",
                    "cooldown_pt_date": m_st.cooldown_pt_date if m_st and cd_rem else "",
                    "supported": supported,
                    "required_tier": req_tier,
                    "used": used,
                    "limit": daily_lim,
                    "remaining": rem,
                    "remaining_pct": rem_pct,
                    "tokens_used": tok_used,
                    "token_limit": tok_lim,
                    "token_remaining_pct": tok_rem_pct,
                    "cooldown_remaining": cd_rem,
                    "drip_mode": bool(m_st.drip_mode) if m_st else False,
                    "available": acc_avail,
                }
                if supported and acc.enabled:
                    pt = pool_totals[m]
                    for key, amount in (
                        ("eligible_accounts", 1), ("used", used), ("limit", daily_lim),
                        ("remaining", rem if acc_avail else 0),
                        ("tokens_used", tok_used), ("token_limit", tok_lim),
                        ("tokens_remaining", max(0, tok_lim - tok_used) if acc_avail else 0),
                        ("available_accounts", int(acc_avail)), ("cooling_accounts", int(cd_rem > 0)),
                    ):
                        pt[key] = int(pt[key]) + amount
                    for key in ("billable_used", "settled_effective_remaining", "effective_remaining",
                                "inflight_reqs", "inflight_toks"):
                        pt[key] = int(pt[key]) + int(bucket[key])
                    benchmark = int(bucket["benchmark_tokens"])
                    if benchmark:
                        pt["min_benchmark_tokens"] = min(
                            int(pt["min_benchmark_tokens"]) or benchmark, benchmark
                        )
                    if (cd_rem and m_st and m_st.cooldown_reason == "daily_quota"
                            and m_st.cooldown_pt_date == current_la):
                        pt["daily_exhausted_accounts"] = int(pt["daily_exhausted_accounts"]) + 1

            rows.append(
                {
                    "account_id": acc.id,
                    "name": acc.name or acc.email or acc.id,
                    "email": acc.email or "",
                    "tier": tier_str,
                    "enabled": bool(acc.enabled),
                    "session_expired": bool(st.session_expired),
                    "verification_required": bool(st.verification_required),
                    "auth_errors": st.auth_errors,
                    "last_auth_error": st.last_auth_error,
                    "last_auth_verified_at": st.last_auth_verified_at,
                    "restricted_remaining": max(0, int(st.restricted_until - now))
                    if st.restricted_until > now
                    else 0,
                    "models": cells,
                }
            )

        for totals in pool_totals.values():
            totals["all_daily_exhausted"] = bool(
                totals["eligible_accounts"] and
                totals["daily_exhausted_accounts"] == totals["eligible_accounts"]
            )

        tier_ref: dict[str, object] = {}
        try:
            tier_ref = get_configured_tier_quotas()
        except Exception:
            tier_ref = {}

        return {
            "strategy": strategy,
            "pt_date": current_la,
            "models": observed,
            "model_labels": label_map,
            "accounts": rows,
            "pool_totals": pool_totals,
            "tier_quotas": tier_ref,
        }
