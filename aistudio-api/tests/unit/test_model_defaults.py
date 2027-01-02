from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from aistudio_api.application.gggateway_catalog import built_in_quota_cap
from aistudio_api.infrastructure.gateway.model_defaults import (
    invalidate_config_cache,
    resolve_model_defaults,
    resolve_tier_quota_limits,
    validate_config_sections,
)
from aistudio_api.infrastructure.gateway.model_discovery import ModelDiscoveryService
from aistudio_api.infrastructure.gateway.wire_types import AistudioImageOutputMode


def test_resolve_model_defaults_uses_repo_config_for_gemma():
    defaults = resolve_model_defaults("models/gemma-4-31b-it")

    assert defaults.default_tools == ()
    assert defaults.is_image_model is False
    assert defaults.safety_settings == (
        (None, None, 7, 5),
        (None, None, 8, 5),
        (None, None, 9, 5),
        (None, None, 10, 5),
    )


def test_resolve_model_defaults_merges_yaml_profiles(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
model_defaults:
  profiles:
    - name: gemini_models
      match:
        prefixes: [gemini-]
      generation_config_defaults:
        response_mime_type: application/json
    - name: image_models
      match:
        contains: [image]
      is_image_model: true
      generation_config_defaults:
        image_output_mode: text_and_image
        thinking_config:
          level: HIGH
          mode: 9
        media_resolution: HIGH
      clear_generation_config_indexes: [7, 17]
      disable_safety_settings: true
  models:
    gemini-3.1-flash-image-preview:
      generation_config_defaults:
        response_mime_type: null
"""
    )

    defaults = resolve_model_defaults(
        "models/gemini-3.1-flash-image-preview", config_path=config_path
    )

    assert defaults.is_image_model is True
    assert defaults.disable_safety_settings is True
    assert defaults.clear_generation_config_indexes == (7, 17)
    assert defaults.generation_config_defaults["response_mime_type"] is None
    assert (
        defaults.generation_config_defaults["image_output_mode"]
        == AistudioImageOutputMode.text_and_image()
    )
    assert defaults.generation_config_defaults["thinking_config"] == [9, None, None, 3]
    assert defaults.generation_config_defaults["media_resolution"] == 3


def test_resolve_model_defaults_coerces_safety_settings(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
model_defaults:
  profiles:
    - name: gemini_models
      match:
        prefixes: [gemini-]
      safety_settings:
        Harassment: 1
        Hate: 2
        Sexually Explicit: 3
        Dangerous Content: 5
"""
    )

    defaults = resolve_model_defaults(
        "models/gemini-2.5-flash", config_path=config_path
    )

    assert defaults.safety_settings == (
        (None, None, 7, 1),
        (None, None, 8, 2),
        (None, None, 9, 3),
        (None, None, 10, 5),
    )


def test_resolve_model_defaults_supports_image_default_tool_names(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
model_defaults:
  profiles:
    - name: image_models
      match:
        contains: [image]
      is_image_model: true
      default_tools:
        - google_search_and_image_search
"""
    )

    defaults = resolve_model_defaults(
        "models/gemini-3.1-flash-image-preview", config_path=config_path
    )

    assert defaults.is_image_model is True
    assert defaults.default_tools == ("google_search_and_image_search",)


def test_resolve_model_defaults_keeps_gemini_four_tool_config(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
model_defaults:
  profiles:
    - name: gemini_models
      match:
        prefixes: [gemini-]
      default_tools:
        - google_search
        - code_execution
        - google_maps
        - url_context
"""
    )

    defaults = resolve_model_defaults(
        "models/gemini-3.5-flash", config_path=config_path
    )

    assert defaults.default_tools == (
        "google_search",
        "code_execution",
        "google_maps",
        "url_context",
    )


def test_resolve_model_defaults_model_override_replaces_profile_tools_and_flags(
    tmp_path,
):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
model_defaults:
  profiles:
    - name: gemini_models
      match:
        prefixes: [gemini-]
      default_tools:
        - google_search
      disable_safety_settings: true
  models:
    gemini-3.5-flash:
      default_tools:
        - code_execution
      disable_safety_settings: false
"""
    )

    defaults = resolve_model_defaults(
        "models/gemini-3.5-flash", config_path=config_path
    )

    assert defaults.default_tools == ("code_execution",)
    assert defaults.disable_safety_settings is False


def test_resolve_model_defaults_drop_unsupported_params_inheritance(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
model_defaults:
  drop_unsupported_params: true
  profiles:
    - name: strict_profile
      match:
        prefixes: [strict-]
      drop_unsupported_params: false
    - name: loose_profile
      match:
        prefixes: [loose-]
  models:
    strict-override:
      drop_unsupported_params: true
"""
    )

    assert (
        resolve_model_defaults(
            "loose-model", config_path=config_path
        ).drop_unsupported_params
        is True
    )
    assert (
        resolve_model_defaults(
            "strict-model", config_path=config_path
        ).drop_unsupported_params
        is False
    )
    assert (
        resolve_model_defaults(
            "strict-override", config_path=config_path
        ).drop_unsupported_params
        is True
    )


def test_resolve_tier_quota_limits_supports_token_limits_and_overrides(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
tier_quotas:
  Free:
    neon_models:
      match:
        contains: [neon]
      daily_limit: 50
      daily_token_limit: 10000000
    flash_models:
      match:
        contains: [flash]
      daily_limit: 50
      daily_token_limit: 5000000
    default_limit: 20
  Pro:
    neon_models:
      match:
        contains: [neon]
      daily_limit: 50
      daily_token_limit: 15000000
    pro_models:
      match:
        contains: [pro]
      daily_limit: 50
      daily_token_limit: 13000000
    default_limit: 50
  overrides:
    gemini-4-carbon:
      daily_limit: 120
      daily_token_limit: 8000000
    gemini-legacy: 33
"""
    )

    neon_free = resolve_tier_quota_limits("Free", "gemini-4-neon", config_path=config_path)
    assert neon_free.daily_limit == 0
    assert neon_free.daily_token_limit == 0

    f_free = resolve_tier_quota_limits("Free", "gemini-3.6-flash", config_path=config_path)
    assert f_free.daily_limit == 50
    assert f_free.daily_token_limit == 5_000_000

    neon_pro = resolve_tier_quota_limits("Pro", "gemini-4-neon", config_path=config_path)
    assert neon_pro.daily_limit == 50
    assert neon_pro.daily_token_limit == 15_000_000

    retired = resolve_tier_quota_limits("Pro", "gemini-3.1-pro-preview", config_path=config_path)
    assert retired.daily_limit == retired.daily_token_limit == 0

    helium = resolve_tier_quota_limits("Pro", "gemini-helium", config_path=config_path)
    assert helium.daily_limit == 100
    assert helium.daily_token_limit == 25_000_000
    for alias in ("pg-gemini-helium", "gemini-4-helium", "4he"):
        assert resolve_tier_quota_limits("Pro", alias, config_path=config_path) == helium

    ov_obj = resolve_tier_quota_limits("Free", "models/gemini-4-carbon", config_path=config_path)
    assert ov_obj.daily_limit == ov_obj.daily_token_limit == 0

    ov_scalar = resolve_tier_quota_limits("Free", "gemini-legacy", config_path=config_path)
    assert ov_scalar.daily_limit == 33
    assert ov_scalar.daily_token_limit is None


def test_repo_config_matches_playground_quotas_and_paid_tiers(monkeypatch):
    repo_config = Path(__file__).resolve().parents[2] / "config.yaml"
    monkeypatch.setenv("AISTUDIO_CONFIG_FILE", str(repo_config))

    invalidate_config_cache()

    svc = ModelDiscoveryService()
    caps = {
        "gemini-4-carbon": {"Ultra": (150, 20_000_000)},
        "gemini-4-neon": {"Pro": (50, 15_000_000), "Ultra": (100, 13_333_333)},
        "gemini-helium": {
            "Free": (50, 10_000_000), "Pro": (100, 25_000_000), "Ultra": (150, 35_000_000),
        },
    }
    for model, tiers in caps.items():
        assert svc.is_paid_model(model) == ("Free" not in tiers)
        for tier in ("Free", "Pro", "Ultra", "Ultra_20X"):
            base_tier = "Ultra" if tier == "Ultra_20X" else tier
            expected = tiers.get(base_tier, (0, 0))
            assert svc.is_model_allowed_for_tier(model, tier) == (base_tier in tiers)
            assert built_in_quota_cap(model, tier) == expected
            limits = resolve_tier_quota_limits(tier, model, config_path=repo_config)
            assert limits == resolve_tier_quota_limits(tier, f"models/{model}", config_path=repo_config)
            assert limits.daily_limit == expected[0]
            assert limits.daily_token_limit == expected[1]


def test_validate_config_sections_rejects_invalid_quota_and_rotator():
    validate_config_sections(
        {
            "tier_quotas": {
                "Free": {
                    "flash_models": {"match": {"contains": ["flash"]}, "daily_limit": 50, "daily_token_limit": 5000000},
                    "default_limit": 20,
                },
                "overrides": {"gemini-4-neon": {"daily_limit": 60, "daily_token_limit": None}},
            },
            "paid_model_rules": {
                "ultra_required": {"contains": ["carbon"], "required_tiers": ["Ultra", "Ultra_20X"]}
            },
            "rotator": {"strategy": "sticky", "stickiness_threshold": 0.8, "tier_weights": {"Free": 0.0}},
        }
    )

    with pytest.raises(ValueError, match="daily_limit"):
        validate_config_sections({"tier_quotas": {"Free": {"flash": {"daily_limit": 0}}}})

    with pytest.raises(ValueError, match="stickiness_threshold"):
        validate_config_sections({"rotator": {"stickiness_threshold": 1.5}})


@pytest.mark.parametrize("strategy,expected", [
    ("per_model_round_robin", "waterfilling_2d"), ("sticky", "sticky"), (None, "waterfilling_2d"),
])
def test_v304_rotator_upgrade_on_load(tmp_path, strategy, expected):
    from aistudio_api.infrastructure.gateway.model_defaults import (
        POOL_DEFAULTS, get_configured_rotator_settings, get_pool_capacity_settings,
    )

    path = tmp_path / "config.yaml"
    raw = "rotator:\n  queue_timeout_sec: 17\n"
    if strategy:
        raw += f"  strategy: {strategy}\n  per_account_concurrency: 4\n  ultra_per_account_concurrency: 1\n"
    path.write_bytes(raw.encode())
    assert POOL_DEFAULTS["strategy"] == "waterfilling_2d"
    for read in (get_configured_rotator_settings, get_pool_capacity_settings):
        pool = read(path)
        assert pool["strategy"] == expected and pool["queue_timeout_sec"] == 17
        actual = pool["per_account_concurrency"], pool["ultra_per_account_concurrency"]
        assert actual == ((4, 1) if strategy == "sticky" else (3, 3))
    assert path.read_bytes() == raw.encode()


@pytest.mark.parametrize("label", ["Provisional", "Ultrasonic", "Plus", "Free", "ultra trial", "nonpro"])
async def test_exact_capacity_tiers_across_reservations_and_matrix(monkeypatch, label):
    from aistudio_api.application import account_rotator as rot
    from aistudio_api.application.rotator_models import NoEligibleAccount, QuotaExhausted
    from aistudio_api.infrastructure.account.account_store import AccountMeta

    monkeypatch.setattr(rot.settings, "persist_rotator", False)
    account = AccountMeta("a", "a", None, "", tier=label)
    store = SimpleNamespace(list_accounts=lambda: [account], get_account=lambda aid: account,
                            is_cookie_generation_current=lambda aid, cookie: True)
    pool = rot.AccountRotator(store)
    helium = "gemini-helium"
    assert built_in_quota_cap(helium, label) == (50, 10_000_000)
    for model in ("gemini-4-carbon", "gemini-4-neon"):
        assert built_in_quota_cap(model, label) == (0, 0)
        assert not pool.is_account_available("a", model)
        with pytest.raises(NoEligibleAccount):
            await pool.reserve_attempt(model, 1, timeout_sec=0.2)
    with pytest.raises(QuotaExhausted):
        await pool.reserve_attempt(helium, 10_000_001, timeout_sec=0.2)
    lease = await pool.reserve_attempt(helium, 1, timeout_sec=0.2)
    try:
        matrix = pool.get_quota_matrix()
        cells = matrix["accounts"][0]["models"]
        assert not cells["gemini-4-neon"]["supported"] and not cells["gemini-4-carbon"]["supported"]
        assert cells[helium]["daily_limit"] == 50 and cells[helium]["inflight_reqs"] == 1
        assert matrix["pool_totals"][helium]["available_accounts_by_tier"] == {"free": 1, "pro": 0, "ultra": 0}
    finally:
        lease.release()


async def test_default_verify_makersuite_auth_blocked_zero_dispatch(monkeypatch):
    from aistudio_api.infrastructure.account import cookie_parser as cookies
    from aistudio_api.infrastructure.gateway import egress_gate

    monkeypatch.setattr(egress_gate, "egress_blocked", lambda: True)
    send = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    for probe in (cookies.verify_makersuite_auth, cookies.probe_account_email, cookies.probe_account_benefit_tier,
                  cookies.probe_aistudio_session, cookies.probe_google_accounts_infinite, cookies.rotate_google_cookies):
        with pytest.raises(egress_gate.EgressBlocked, match="egress_blocked"):
            await probe({"SAPISID": "test", "__Secure-1PSIDTS": "seed"})
    send.assert_not_awaited()


@pytest.mark.parametrize("case", ["redirect", "fallback", "rotate", "enumerate"])
async def test_google_dispatch_rechecks_gate_after_each_response(monkeypatch, case):
    from aistudio_api.infrastructure.account import cookie_parser as cookies
    from aistudio_api.infrastructure.gateway import egress_gate

    requests = []
    monkeypatch.setattr(egress_gate, "egress_blocked", lambda: bool(requests))

    def first(request):
        requests.append(request)
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://accounts.google.com/"})
        return httpx.Response(200, text="init('dynamic')")

    data = {"SAPISID": "test", "__Secure-1PSIDTS": "seed"}
    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_type(
        transport=httpx.MockTransport(first), **{k: v for k, v in kw.items() if k != "proxy"},
    ))
    with pytest.raises(egress_gate.EgressBlocked):
        if case == "rotate":
            async with httpx.AsyncClient() as borrowed:
                await cookies.rotate_google_cookies(data, client=borrowed)
        elif case == "enumerate":
            await cookies.probe_google_accounts_infinite(data)
        else:
            await cookies.probe_account_email(data)
    assert len(requests) == 1


async def test_blocked_account_import_does_not_save_credentials(monkeypatch):
    from fastapi import HTTPException
    from aistudio_api.api import routes_accounts as routes
    from aistudio_api.infrastructure.gateway import egress_gate

    monkeypatch.setattr(egress_gate, "egress_blocked", lambda: True)
    service = Mock()
    for handler, request in (
        (routes.probe_and_import, routes.ProbeAndImportRequest(cookies="SAPISID=test", auth_user="0")),
        (routes.import_cookies, routes.ImportCookiesRequest(cookies="SAPISID=test")),
        (routes.import_bundle, routes.ImportBundleRequest(accounts=[routes.BundleAccountItem(cookies="SAPISID=test")])),
    ):
        with pytest.raises(HTTPException) as blocked:
            await handler(request, service, Mock())
        assert blocked.value.status_code == 503 and not service.mock_calls


@pytest.mark.parametrize("before_rotation", [True, False])
async def test_gate_closing_during_401_recovery_is_not_a_retry(monkeypatch, tmp_path, before_rotation):
    from fastapi import HTTPException
    from aistudio_api.application import api_service_gemini as svc, gemini_retry_policy
    from aistudio_api.infrastructure.gateway import egress_gate

    path = tmp_path / "auth.json"
    path.write_bytes(b'{"cookies":{"SAPISID":"test"}}')
    account = SimpleNamespace(id="a", auth_user="0")
    service = Mock()
    service.get_account_auth_path.return_value = path
    service.rotate_account_cookies = AsyncMock(return_value={"ok": False})
    monkeypatch.setattr(svc.runtime_state, "account_service", service)
    monkeypatch.setattr(svc, "_request_account", lambda ctx: (account, "a"))
    monkeypatch.setattr(svc, "_is_request_generation_current", lambda ctx: True)
    monkeypatch.setattr(svc, "_expire_and_switch", AsyncMock())
    monkeypatch.setattr(egress_gate, "egress_blocked", lambda: before_rotation or service.rotate_account_cookies.await_count > 0)
    send = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(HTTPException) as blocked:
        await gemini_retry_policy.handle_attempt_exception(
            svc.RequestError(401, "expired"), attempt=0, model_path="gemini-helium", normalized_model=None,
        )
    assert blocked.value.status_code == 503
    assert service.rotate_account_cookies.await_count == int(not before_rotation)
    send.assert_not_awaited()
    svc._expire_and_switch.assert_not_awaited()
