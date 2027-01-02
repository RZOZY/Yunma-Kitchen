"""Per-model quota accounting and account snapshots for the rotator."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import date

from .gggateway_catalog import DAILY_CAPS, capacity_tier
from .rotator_models import CARBON, LANE_LIMIT

_WINDOW = 128
_PRIOR_SIZE = 12


@dataclass(slots=True)
class BenchmarkBucket:
    pt_date: str
    samples: deque[int] = field(default_factory=lambda: deque(maxlen=_WINDOW))
    prior_count: int = 0

    def append(self, total: int) -> None:
        # Virtual observations always occupy the oldest prefix of the deque.
        if self.prior_count and len(self.samples) == _WINDOW:
            self.prior_count -= 1
        self.samples.append(total)

    def benchmark(self, model: str, *, decay: bool = False) -> int:
        ratios = [q // n for n, q in DAILY_CAPS.get(model, {}).values() if n and q]
        cold = min(ratios, default=133_333)
        if not self.samples:
            return cold
        floor = min(cold, 133_333)
        max_input = 120_000 if model == CARBON else 200_000
        ceiling = max(max(ratios, default=cold), max_input + 65_536)
        ordered = sorted(self.samples)
        p75 = ordered[(3 * len(ordered) - 1) // 4]
        bounded = max(floor, min(ceiling, p75))
        if decay:
            return max(floor, min(ceiling, round(0.5 * bounded + 0.5 * cold)))
        return bounded

    def to_dict(self) -> dict[str, object]:
        return {
            "pt_date": self.pt_date, "samples": list(self.samples), "prior_count": self.prior_count,
        }

    @classmethod
    def from_dict(cls, raw: dict, today: str) -> BenchmarkBucket | None:
        try:
            day = date.fromisoformat(str(raw.get("pt_date"))).isoformat()
        except ValueError:
            return None
        samples = raw.get("samples")
        if day > today or not isinstance(samples, list):
            return None
        count = raw.get("prior_count", 0)
        prefix = min(_PRIOR_SIZE, count) if type(count) is int else 0
        bucket = cls(day)
        for i, value in enumerate(samples):
            if type(value) is int and value > 0:
                bucket.append(value)
                if i < prefix:
                    bucket.prior_count += 1
        return bucket


@dataclass(frozen=True, slots=True)
class WaterBalance:
    requests: int
    tokens: int | None
    benchmark: int

    def fits(self, w_plus: int) -> bool:
        return self.requests > 0 and (self.tokens is None or self.tokens >= max(1, w_plus))

    def after(self, requests: int, tokens: int) -> WaterBalance:
        return WaterBalance(
            max(0, self.requests - requests),
            None if self.tokens is None else max(0, self.tokens - tokens),
            self.benchmark,
        )

    @property
    def height(self) -> float:
        if self.tokens is None:
            return float(self.requests)
        return min(float(self.requests), self.tokens / self.benchmark)

    def envelope(self, threshold: int) -> int:
        if self.tokens is None:
            return self.requests
        return min(self.requests, self.tokens // threshold)

    @property
    def bottleneck_axis(self) -> str:
        if not self.fits(0):
            return "exhausted"
        if self.tokens is None:
            return "requests"
        token_requests = self.tokens // self.benchmark
        if token_requests == self.requests:
            return "balanced"
        return "tokens" if token_requests < self.requests else "requests"


class RotatorMatrixMixin:
    def _lanes(self, account_id: str) -> dict[str, int]:
        active = self.get_in_flight(account_id)
        carbon = self._carbon_in_flight.get(account_id, 0)
        return {
            "active": active, "active_carbon": carbon,
            "active_non_carbon": active - carbon, "limit": LANE_LIMIT,
        }

    def _benchmark_bucket(self, norm_m: str, pt_date: str) -> BenchmarkBucket:
        bucket = self._benchmarks.get(norm_m)
        if bucket and pt_date < bucket.pt_date:
            # A stale balance lookup cannot rewind or overwrite today's observations.
            return BenchmarkBucket(pt_date)
        if bucket is None or bucket.pt_date != pt_date:
            fresh = BenchmarkBucket(pt_date)
            if bucket and bucket.samples:
                # Recompute the closing P75 even if the 15s cache is still warm.
                prior = bucket.benchmark(norm_m, decay=True)
                fresh.samples.extend([prior] * _PRIOR_SIZE)
                fresh.prior_count = _PRIOR_SIZE
            self._benchmarks[norm_m] = bucket = fresh
            self._benchmark_cache.pop(norm_m, None)
        return bucket

    def _sliding_benchmark(self, norm_m: str, pt_date: str | None = None) -> int:
        """Pool P75 cached for at most 15 seconds within a single PT day."""
        from . import account_rotator as _rot

        day = pt_date or _rot.get_pacific_date_key()
        now = _rot.time.monotonic()
        cached = self._benchmark_cache.get(norm_m)
        if cached and cached[0] == day and now < cached[1]:
            return cached[2]
        bucket = self._benchmark_bucket(norm_m, day)
        benchmark = bucket.benchmark(norm_m)
        if bucket is self._benchmarks[norm_m]:
            self._benchmark_cache[norm_m] = (day, now + 15.0, benchmark)
        return benchmark

    def _balances(
        self, account_id: str, norm_m: str, tier: str, pt_date: str,
    ) -> tuple[WaterBalance, WaterBalance, dict[str, int]]:
        from aistudio_api.infrastructure.gateway.model_defaults import resolve_tier_quota_limits

        key = (pt_date, account_id, norm_m)
        limits = resolve_tier_quota_limits(tier, norm_m)
        st = self.get_account_stats(account_id)
        if st is not None:
            st._check_date_reset(pt_date)
        row = st.daily_models.get(norm_m) if st else None
        used = row.billable_used if row else 0
        tokens = row.total_tokens if row else 0
        tok_lim = max(0, limits.daily_token_limit or 0)
        settled = WaterBalance(
            max(0, limits.daily_limit - used),
            max(0, tok_lim - tokens) if tok_lim else None,
            self._sliding_benchmark(norm_m, pt_date),
        )
        reqs = self._model_inflight_reqs.get(key, 0)
        toks = self._model_inflight_toks.get(key, 0)
        return settled, settled.after(reqs, toks), {
            "daily_limit": limits.daily_limit, "token_limit": tok_lim,
            "billable_used": used, "tokens_used": tokens,
            "inflight_reqs": reqs, "inflight_toks": toks,
            "benchmark_tokens": max(1, tok_lim // limits.daily_limit)
            if limits.daily_limit and tok_lim else 0,
            "sliding_benchmark_tokens": settled.benchmark,
        }

    def evaluate_account_model_bucket(
        self, account_id: str, model: str, tier: str
    ) -> dict[str, int | float | bool]:
        from . import account_rotator as _rot

        norm_m = _rot.normalize_model_key(model) or "general"
        settled, current, bucket = self._balances(account_id, norm_m, tier, _rot.get_pacific_date_key())
        st = self.get_account_stats(account_id)
        available = (
            st is not None
            and self.is_account_available(account_id, norm_m)
            and not st.auth_unverified
        )
        return {
            **bucket,
            "available": available,
            "water_level_h": current.height if available else 0.0,
            "settled_effective_remaining": int(settled.height) if available else 0,
            "effective_remaining": int(current.height) if available else 0,
        }

    def get_all_stats(self) -> dict[str, object]:
        # Keep the historical direct account-id lookup.
        return {**self.get_account_rows(), **self.region_status()}

    def get_rotation_snapshot(self) -> dict[str, object]:
        return {"accounts": self.get_account_rows(), **self.region_status()}

    def get_account_rows(self) -> dict[str, dict[str, object]]:
        """获取所有账号的运行透视与配额状态。"""
        from . import account_rotator as _rot

        from .gggateway_catalog import GGGATEWAY_BASE_MODELS

        model_keys = tuple(spec.upstream_model for spec in GGGATEWAY_BASE_MODELS)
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

            for m_key in dict.fromkeys((*model_keys, *stats.daily_models)):
                m_stats = stats.daily_models.get(m_key) or _rot.AccountModelDailyStats()
                bucket = self.evaluate_account_model_bucket(account.id, m_key, tier_str)
                today_total_requests += m_stats.requests
                today_total_tokens += m_stats.total_tokens
                quota = int(bucket["daily_limit"])
                token_quota = int(bucket["token_limit"]) or None
                req_pct = round((m_stats.requests / max(1, quota)) * 100, 1)
                tok_pct = (
                    round((m_stats.total_tokens / token_quota) * 100, 1)
                    if token_quota and token_quota > 0
                    else 0.0
                )
                used_pct = max(req_pct, tok_pct)
                deadline = max(m_stats.cooldown_until, m_stats.model_locked_until)
                rem_cd = max(0, _rot.math.ceil(deadline - now))
                lock_rem = max(0, _rot.math.ceil(m_stats.model_locked_until - now))
                if rem_cd:
                    # Model isolation does not place the account itself on cooldown.
                    remaining = max(remaining, m_stats.cooldown_until - now)
                    model_cooldowns_dict[m_key] = {
                        "cooldown_remaining": rem_cd,
                        "cooldown_until": deadline,
                        "resets_at": _rot.datetime.fromtimestamp(deadline, _rot.UTC).isoformat(),
                        "drip_mode": m_stats.drip_mode,
                    }

                today_models_data[m_key] = {
                    **bucket,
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
                    "model_locked_remaining": lock_rem,
                    "model_locked_reason": m_stats.model_locked_reason if lock_rem else "",
                    "drip_mode": m_stats.drip_mode,
                    "is_available": bucket["available"],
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
            elif remaining > 0:
                health = "cooldown"
            result[account.id] = {
                "health_state": health,
                "verification_required": stats.verification_required,
                "verification_reason": stats.verification_reason,
                "verification_required_at": stats.verification_required_at,
                "in_flight": self.get_in_flight(account.id),
                "lanes": self._lanes(account.id),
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

        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
            get_configured_tier_quotas,
        )
        from aistudio_api.infrastructure.gateway.model_discovery import model_discovery

        rot_cfg = get_configured_rotator_settings()
        strategy = str(rot_cfg.get("strategy") or "waterfilling_2d").strip().lower()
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
        # Physical capacity is pool-wide even for a filtered matrix.
        shared_models = ("gemini-4-neon", "gemini-helium")
        evaluated = list(dict.fromkeys((*observed, *shared_models)))
        paid_lanes: dict[str, int] = {}
        free_helium: set[str] = set()

        def _tier_allows(model_name: str, tier: str) -> tuple[bool, str]:
            try:
                allowed_by_disc = model_discovery.is_model_allowed_for_tier(model_name, tier)
            except Exception:
                allowed_by_disc = True
            req_t = req_tier_map.get(model_name, "")
            if not req_t:
                try:
                    req_t = model_discovery.get_required_tier(model_name) or "Free"
                except Exception:
                    req_t = "Free"
            if req_t == "Ultra" and tier != "ultra":
                return False, "Ultra"
            if req_t == "Pro" and tier == "free":
                return False, "Pro"
            return bool(allowed_by_disc), req_t or "Free"

        rows: list[dict[str, object]] = []
        available_tiers = {m: {"free": 0, "pro": 0, "ultra": 0} for m in observed}
        net_requests = dict.fromkeys(observed, 0)
        net_tokens = dict.fromkeys(observed, 0)
        carbon_eligible = 0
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
                "sliding_benchmark_tokens": self._sliding_benchmark(m, current_la),
                "tokens_remaining": 0,
                "daily_exhausted_accounts": 0,
            }
            for m in observed
        }

        for acc in self._store.list_accounts():
            st = self._stats.get(acc.id, _rot.AccountStats(account_id=acc.id))
            st._check_date_reset(current_la)
            tier_str = getattr(acc, "tier", "Free") or "Free"
            # Preserve the benefit label on the row, but use only the three capacity tiers.
            tier = capacity_tier(tier_str)
            cells: dict[str, dict[str, object]] = {}
            for m in evaluated:
                norm_m = _rot.normalize_model_key(m) or m
                m_st = st.daily_models.get(norm_m)
                supported, req_tier = _tier_allows(norm_m, tier)
                bucket = self.evaluate_account_model_bucket(acc.id, norm_m, tier)
                used = int(bucket["billable_used"])
                tok_used = int(bucket["tokens_used"])
                daily_lim = int(bucket["daily_limit"]) if supported else 0
                tok_lim = int(bucket["token_limit"]) if supported else 0
                rem = max(0, daily_lim - used)
                tok_rem = max(0, tok_lim - tok_used)
                rem_pct = round((rem / max(1, daily_lim)) * 100.0, 1) if supported else 0.0
                tok_rem_pct = (
                    round((tok_rem / tok_lim) * 100.0, 1)
                    if (supported and tok_lim > 0)
                    else None
                )
                cd_rem = max(0, _rot.math.ceil(st._model_cooldown_until(norm_m) - now))
                lock_rem = max(0, _rot.math.ceil(m_st.model_locked_until - now)) if m_st else 0
                acc_avail = bool(
                    acc.enabled and supported and bucket["available"]
                    and rem > 0 and (tok_lim <= 0 or tok_rem > 0)
                )
                if acc_avail and m in shared_models:
                    if tier in ("pro", "ultra"):
                        paid_lanes[acc.id] = LANE_LIMIT - 1 if tier == "ultra" else LANE_LIMIT
                    elif m == "gemini-helium":
                        free_helium.add(acc.id)
                if m not in observed:
                    continue
                if acc_avail:
                    available_tiers[m][tier] += 1
                    # Measure the remaining axes after reservations, only on usable accounts.
                    if bucket["water_level_h"] > 0:
                        net_requests[m] += rem - int(bucket["inflight_reqs"])
                        net_tokens[m] += max(0, tok_rem - int(bucket["inflight_toks"]))
                        if m == CARBON and tier == "ultra":
                            carbon_eligible += 1
                else:
                    bucket["water_level_h"] = 0.0
                    bucket["settled_effective_remaining"] = bucket["effective_remaining"] = 0
                cells[m] = {
                    **bucket,
                    "daily_limit": daily_lim,
                    "cooldown_reason": m_st.cooldown_reason if m_st and m_st.cooldown_until > now else "",
                    "cooldown_pt_date": m_st.cooldown_pt_date if m_st and m_st.cooldown_until > now else "",
                    "model_locked_remaining": lock_rem,
                    "model_locked_reason": m_st.model_locked_reason if m_st and lock_rem else "",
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
                        ("tokens_remaining", tok_rem if acc_avail else 0),
                        ("cooling_accounts", int(cd_rem > 0)),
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
                    if (m_st and m_st.cooldown_until > now and m_st.cooldown_reason == "daily_quota"
                            and m_st.cooldown_pt_date == current_la):
                        pt["daily_exhausted_accounts"] = int(pt["daily_exhausted_accounts"]) + 1

            rows.append(
                {
                    "account_id": acc.id,
                    "name": acc.name or acc.email or acc.id,
                    "email": acc.email or "",
                    "tier": tier_str,
                    "tier_checked_at": getattr(acc, "tier_checked_at", None),
                    "enabled": bool(acc.enabled),
                    "session_expired": bool(st.session_expired),
                    "verification_required": bool(st.verification_required),
                    "auth_errors": st.auth_errors,
                    "last_auth_error": st.last_auth_error,
                    "last_auth_verified_at": st.last_auth_verified_at,
                    "restricted_remaining": max(0, int(st.restricted_until - now))
                    if st.restricted_until > now
                    else 0,
                    "lanes": self._lanes(acc.id),
                    "models": cells,
                }
            )

        for m, totals in pool_totals.items():
            history = self._benchmarks[m]
            totals["benchmark_sample_count"] = len(history.samples) - history.prior_count
            totals["benchmark_source"] = (
                "prior_blend" if history.prior_count else "live" if history.samples else "cold_default"
            )
            totals["bottleneck_axis"] = WaterBalance(
                net_requests[m], net_tokens[m] if totals["token_limit"] else None,
                int(totals["sliding_benchmark_tokens"]),
            ).bottleneck_axis
            if m == CARBON:
                totals["carbon_dual_active"], totals["carbon_dual_max"] = self._carbon_dual_counts(
                    carbon_eligible
                )
            tiers = available_tiers[m]
            totals["available_accounts"] = sum(tiers.values())
            totals["available_accounts_by_tier"] = tiers
            # The first Carbon lane is reserved on each Ultra. Second Carbon lanes are opportunistic.
            totals["available_lanes"] = (
                tiers["ultra"] if m == CARBON else
                (tiers["free"] + tiers["pro"]) * LANE_LIMIT + tiers["ultra"] * (LANE_LIMIT - 1)
            )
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
            "launch_stagger_sec": self._launch_stagger_sec(),
            "healing_summary": self.healing_summary(),
            "pt_date": current_la,
            "settled_lease_ids": sorted(self._leases_for_day(current_la)),
            "shared_paid_non4c_lanes": sum(paid_lanes.values()),
            "free_helium_lanes": len(free_helium) * LANE_LIMIT,
            "models": observed,
            "model_labels": label_map,
            "accounts": rows,
            "pool_totals": pool_totals,
            "tier_quotas": tier_ref,
        }
