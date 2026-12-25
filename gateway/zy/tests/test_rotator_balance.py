"""Tests for per-model quota-balanced account scheduling across Pro & Ultra accounts."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

_AISTUDIO_SRC = Path(__file__).resolve().parents[3] / "aistudio-api" / "src"
if str(_AISTUDIO_SRC) not in sys.path:
    sys.path.insert(0, str(_AISTUDIO_SRC))

from aistudio_api.application.account_rotator import AccountRotator  # noqa: E402
from aistudio_api.infrastructure.gateway.model_defaults import (  # noqa: E402
    invalidate_config_cache,
)


@dataclass
class _FakeAccount:
    id: str
    name: str
    email: str
    tier: str
    enabled: bool = True
    auth_user: str = "0"
    group: str = "default"
    notes: str = ""


class _FakeAccountStore:
    def __init__(self, accounts: list[_FakeAccount]) -> None:
        self._accounts = accounts

    def list_accounts(self) -> list[_FakeAccount]:
        return list(self._accounts)

    def get_account(self, account_id: str) -> _FakeAccount | None:
        return next((a for a in self._accounts if a.id == account_id), None)


def test_quota_balanced_proportional_pro_and_ultra(monkeypatch, tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
rotator:
  strategy: quota_balanced
  protect_ultra_tier: false
  cooldowns:
    rate_limited_short: 60
    rate_limited_drip: 300
    rate_limited_drip_extended: 600
tier_quotas:
  Pro:
    neon_models:
      match: {contains: ["neon"]}
      daily_limit: 50
    pro_preview_models:
      match: {contains: ["3.1-pro-preview"]}
      daily_limit: 50
    default_limit: 50
  Ultra:
    neon_models:
      match: {contains: ["neon"]}
      daily_limit: 100
    pro_preview_models:
      match: {contains: ["3.1-pro-preview"]}
      daily_limit: 100
    carbon_models:
      match: {contains: ["carbon"]}
      daily_limit: 150
    default_limit: 200
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("AISTUDIO_CONFIG_FILE", str(cfg_file))
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "rotator_state.json"))
    invalidate_config_cache()

    store = _FakeAccountStore(
        [
            _FakeAccount(id="acc_pro", name="Pro-1", email="pro@example.com", tier="Pro"),
            _FakeAccount(id="acc_ultra", name="Ultra-1", email="ultra@example.com", tier="Ultra"),
        ]
    )
    rotator = AccountRotator(store)  # type: ignore[arg-type]

    # Run 30 Neon requests -> should split 10 Pro (20% of 50) and 20 Ultra (20% of 100)!
    counts = {"acc_pro": 0, "acc_ultra": 0}
    for _ in range(30):
        picked = asyncio.run(rotator.get_next_account(model="gemini-4-neon", allow_ultra_spill=True))
        assert picked is not None
        counts[picked.id] += 1
        rotator.record_success(picked.id, model="gemini-4-neon")

    assert counts["acc_pro"] == 10
    assert counts["acc_ultra"] == 20

    # Cool down Neon on acc_pro -> Neon must go exclusively to acc_ultra,
    # while 3.1 Pro Preview on acc_pro MUST remain fully available!
    rotator.record_rate_limited("acc_pro", model="gemini-4-neon", message="daily quota exhausted")
    for _ in range(3):
        picked_neon = asyncio.run(rotator.get_next_account(model="gemini-4-neon", allow_ultra_spill=True))
        assert picked_neon is not None and picked_neon.id == "acc_ultra"

    assert rotator.is_account_available("acc_pro", model="gemini-3.1-pro-preview") is True
    picked_preview = asyncio.run(rotator.get_next_account(model="gemini-3.1-pro-preview", allow_ultra_spill=True))
    assert picked_preview is not None and picked_preview.id in ("acc_pro", "acc_ultra")

    # Verify Quota Matrix output (including tier gating and token limits)
    matrix = rotator.get_quota_matrix()
    assert matrix["strategy"] == "quota_balanced"
    assert len(matrix["accounts"]) == 2
    pro_row = next(r for r in matrix["accounts"] if r["account_id"] == "acc_pro")
    ultra_row = next(r for r in matrix["accounts"] if r["account_id"] == "acc_ultra")
    assert pro_row["models"]["gemini-4-carbon"]["supported"] is False
    assert pro_row["models"]["gemini-4-carbon"]["required_tier"] == "Ultra"
    assert ultra_row["models"]["gemini-4-carbon"]["supported"] is True
    assert pro_row["models"]["gemini-4-neon"]["used"] in (10, 11)  # V2.4: billable_used excludes rate_limited
    assert pro_row["models"]["gemini-4-neon"]["available"] is False
    assert pro_row["models"]["gemini-3.1-pro-preview"]["available"] is True
    assert pro_row["models"]["gemini-3.1-pro-preview"]["limit"] == 50
    assert ultra_row["models"]["gemini-3.1-pro-preview"]["limit"] == 100


def test_default_protect_ultra_tier_reserves_ultra_until_pro_busy_or_exhausted(
    monkeypatch, tmp_path: Path
) -> None:
    cfg_file = tmp_path / "config_protect.yaml"
    cfg_file.write_text(
        """
rotator:
  strategy: per_model_round_robin
  protect_ultra_tier: true
  cooldowns:
    rate_limited_short: 60
    rate_limited_drip: 300
    rate_limited_drip_extended: 600
tier_quotas:
  Pro:
    neon_models:
      match: {contains: ["neon"]}
      daily_limit: 5
    default_limit: 5
  Ultra:
    neon_models:
      match: {contains: ["neon"]}
      daily_limit: 20
    carbon_models:
      match: {contains: ["carbon"]}
      daily_limit: 20
    default_limit: 20
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("AISTUDIO_CONFIG_FILE", str(cfg_file))
    monkeypatch.setenv("AISTUDIO_ROTATOR_STATE_FILE", str(tmp_path / "rotator_protect.json"))
    invalidate_config_cache()

    store = _FakeAccountStore(
        [
            _FakeAccount(id="acc_0ultra", name="Ultra-1", email="ultra@example.com", tier="Ultra"),
            _FakeAccount(id="acc_9pro", name="Pro-1", email="pro@example.com", tier="Pro"),
        ]
    )
    rotator = AccountRotator(store)  # type: ignore[arg-type]

    # First 5 Neon calls stay 100% on Pro while Pro has headroom (< 5/5), sparing Ultra for 4-carbon
    for _ in range(5):
        picked = asyncio.run(rotator.get_next_account(model="gemini-4-neon"))
        assert picked is not None and picked.id == "acc_9pro"
        rotator.record_success(picked.id, model="gemini-4-neon")

    # Once Pro reaches 5/5 (100% daily quota), call #6 automatically spills over to Ultra's 20 Neon pool!
    spill = asyncio.run(rotator.get_next_account(model="gemini-4-neon", allow_ultra_spill=True))
    assert spill is not None and spill.id == "acc_0ultra"

