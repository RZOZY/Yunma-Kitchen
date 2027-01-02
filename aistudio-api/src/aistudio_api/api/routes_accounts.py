"""账号管理路由。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Body, Depends, HTTPException, Path as FastApiPath, Request
from pydantic import BaseModel, Field

from aistudio_api.api.dependencies import get_account_service, get_runtime_state
from aistudio_api.application.account_import import (
    finish_import,
    save_imported_account,
    save_probed_accounts,
)
from aistudio_api.application.api_service_gemini import classify_gemini_error_payload
from aistudio_api.application.gggateway_catalog import capacity_tier
from aistudio_api.application.tier_reconcile import TierProbe
from aistudio_api.domain.errors import (
    AccountRestrictedError,
    AccountVerificationRequiredError,
    ModelLockedError,
    StaleSessionError,
    TransportError,
    is_account_restricted_payload,
    is_account_verification_required_payload,
    is_region_restricted_payload,
)
from aistudio_api.infrastructure.account import account_store as _account_store_mod
from aistudio_api.infrastructure.account.account_store import AccountMeta
from aistudio_api.infrastructure.account.cookie_parser import (
    load_cookies_from_auth_file,
    parse_cookie_string,
    probe_account_benefit_tier,
    probe_account_email,
)
from aistudio_api.infrastructure.gateway.egress_gate import EgressBlocked, egress_blocked, require_egress
from aistudio_api.infrastructure.gateway.session import SessionContext

if TYPE_CHECKING:
    from aistudio_api.api.state import RuntimeState
    from aistudio_api.application.account_rotator import AccountRotator
    from aistudio_api.application.account_service import AccountService
from aistudio_api.infrastructure.utils.logger import get_logger

log = get_logger("accounts")


async def _guard_account_mutations(request: Request) -> None:
    # Reload only reads files already replicated by the peer.
    if request.method in {"GET", "HEAD", "OPTIONS"} or request.url.path.endswith("/accounts/reload"):
        return
    if not _account_store_mod.is_primary_write_allowed():
        raise HTTPException(403, detail="Account changes require the active primary.")


router = APIRouter(prefix="/accounts", dependencies=[Depends(_guard_account_mutations)])


class AccountResponse(BaseModel):
    id: str
    name: str
    email: str | None
    created_at: str
    last_used: str | None
    auth_user: str = "0"
    cookie_id: str | None = None
    tier: str = "Free"
    tier_checked_at: float | None = None
    enabled: bool = True
    group: str = "default"
    notes: str = ""


def to_account_response(account: AccountMeta) -> AccountResponse:
    cid = getattr(account, "cookie_id", None) or (
        f"cookie_{account.created_at[:16]}"
        if getattr(account, "created_at", None)
        else f"cookie_{account.id}"
    )
    return AccountResponse(
        id=account.id,
        name=account.name,
        email=account.email,
        created_at=account.created_at or "",
        last_used=account.last_used,
        auth_user=getattr(account, "auth_user", "0") or "0",
        cookie_id=cid,
        tier=getattr(account, "tier", "Free") or "Free",
        tier_checked_at=getattr(account, "tier_checked_at", None),
        enabled=getattr(account, "enabled", True),
        group=getattr(account, "group", "default") or "default",
        notes=getattr(account, "notes", "") or "",
    )


class UpdateAccountRequest(BaseModel):
    name: str


class UpdateGroupRequest(BaseModel):
    group: str


class UpdateNotesRequest(BaseModel):
    notes: str


class ToggleAccountRequest(BaseModel):
    enabled: bool | None = None


class PresetResponse(BaseModel):
    id: str
    name: str
    description: str = ""
    action: str = "snapshot"
    account_ids: list[str] = []
    target_tiers: list[str] = []
    target_groups: list[str] = []
    is_system: bool = False
    created_at: str = ""
    updated_at: str = ""


class CreatePresetRequest(BaseModel):
    name: str
    description: str = ""
    action: str = "snapshot"
    account_ids: list[str] = []
    target_tiers: list[str] = []
    target_groups: list[str] = []


class SnapshotPresetRequest(BaseModel):
    name: str
    description: str = ""


class ApplyPresetResponse(BaseModel):
    ok: bool = True
    preset_id: str
    preset_name: str
    enabled_count: int
    disabled_count: int
    enabled_account_ids: list[str]
    disabled_account_ids: list[str]


class ImportCookiesRequest(BaseModel):
    cookies: str
    name: str | None = None
    email: str | None = None
    account_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_\-\.@]+$")
    auth_user: str = "0"
    tier: str | None = None


class ImportCookiesResponse(BaseModel):
    account_id: str
    name: str
    cookie_count: int
    auth_user: str = "0"
    tier: str = "Free"


class ProbeAndImportRequest(BaseModel):
    cookies: str
    name_prefix: str | None = None
    auth_user: str | None = None
    email: str | None = None


class ProbeAndImportResponse(BaseModel):
    imported_count: int
    accounts: list[AccountResponse]


class BundleAccountItem(BaseModel):
    id: str | None = None
    name: str | None = None
    email: str | None = None
    cookies: str
    auth_user: str = "0"
    tier: str | None = None


class ImportBundleRequest(BaseModel):
    file_path: str | None = None
    content: str | None = None
    accounts: list[BundleAccountItem] | None = None


class ImportBundleResponse(BaseModel):
    imported_count: int
    accounts: list[AccountResponse]


class AccountHealthResponse(AccountResponse):
    health_state: str = "healthy"
    session_expired: bool = False
    session_expired_reason: str = ""
    last_auth_verified_at: float = 0.0
    last_success_ts: float = 0.0
    verification_required: bool = False
    verification_reason: str = ""
    verification_required_at: float = 0.0
    cooldown_remaining: int = 0
    model_cooldowns: dict[str, dict[str, object]] = Field(default_factory=dict)


class AccountListResponse(BaseModel):
    accounts: list[AccountHealthResponse]
    region_emergency_stop: bool = False
    region_emergency_reason: str = ""
    region_emergency_at: float = 0.0


@router.get("")
@router.get("/")
async def list_accounts(
    request: Request,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> AccountListResponse | list[AccountResponse]:
    accounts = [to_account_response(a) for a in account_service.list_accounts()]
    # The existing admin relay merges its list with /rotation separately.
    if (not request.url.path.rstrip("/").endswith("/api/accounts")
            or request.headers.get("X-Relay-Source") == "yunma-kitchen"):
        return accounts
    rotator = runtime_state.rotator
    rows = rotator.get_account_rows() if rotator else {}
    result = []
    for account in accounts:
        row = rows.get(account.id, {})
        fields = {key: value for key, value in row.items()
                  if key in AccountHealthResponse.model_fields and key not in AccountResponse.model_fields}
        if not account.enabled:
            fields["health_state"] = "disabled"
        result.append(AccountHealthResponse(**account.model_dump(), **fields))
    return AccountListResponse(accounts=result, **(rotator.region_status() if rotator else {}))


@router.get("/active", response_model=AccountResponse)
async def get_active_account(
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """获取当前活跃账号。"""
    account = account_service.get_active_account()
    if account is None:
        raise HTTPException(status_code=404, detail="没有活跃账号")
    return to_account_response(account)


class ProbePongRequest(BaseModel, extra="forbid"):
    account_ids: list[str] | None = None


def _record_pong_failure(
    rotator: AccountRotator, account_id: str, model: str, exc: Exception
) -> int:
    status = classify_gemini_error_payload(exc)[0]
    message = str(exc)
    if isinstance(exc, AccountVerificationRequiredError) or is_account_verification_required_payload(message):
        rotator.record_verification_required(account_id, message)
    elif (isinstance(exc, AccountRestrictedError) or is_account_restricted_payload(message)
          or is_region_restricted_payload(message)):
        rotator.record_restricted(account_id, reason=message)
    elif status == 429:
        rotator.record_rate_limited(
            account_id, model=model, message=getattr(exc, "quota_detail", message)
        )
    elif status in (401, 403) and not isinstance(exc, ModelLockedError):
        rotator.record_session_expired(
            account_id, model=model, reason="一键真推理测活发现登录态已失效"
        )
    else:
        rotator.record_error(account_id, model=model)
    return status


async def _probe_pong(
    account_ids: list[str], service: AccountService, state: RuntimeState
) -> list[dict[str, object]]:
    """每个账号只发送一次绑定其凭据的推理，不经过轮询或重试。"""
    client, rotator = state.client, state.rotator
    if client is None or rotator is None:
        raise HTTPException(503, detail="服务未就绪")
    slots = asyncio.Semaphore(4)

    async def probe(account_id: str) -> dict[str, object]:
        async with slots:
            started = time.monotonic()
            acc = service.get_account(account_id)
            result: dict[str, object] = {
                "ok": False, "account_id": account_id, "model": "", "latency_ms": 0,
            }
            if not acc:
                return {**result, "status_code": 404, "error": "账号不存在"}
            model = "gemini-4-carbon" if capacity_tier(acc.tier) == "ultra" else "gemini-3.1-pro-preview"
            result["model"] = model
            if not _account_store_mod.is_primary_write_allowed():
                return {**result, "status_code": 403, "error": "仅主节点可测活"}
            if not acc.enabled:
                return {**result, "status_code": 409, "error": "账号已禁用"}
            if rotator.region_emergency_stop:
                return {**result, "status_code": 503, "error": rotator.region_emergency_reason}
            cookie_id = acc.cookie_id
            path = service.get_account_auth_path(account_id)
            cookies = load_cookies_from_auth_file(path) if path else {}
            if not cookies:
                return {**result, "status_code": 409, "error": "账号凭据缺失"}
            ctx = SessionContext(
                account_id=account_id, auth_file=str(path), cookies=cookies,
                cookie_id=cookie_id or "", auth_user=acc.auth_user or "0", tier=acc.tier,
            )

            def current() -> bool:
                return (_account_store_mod.is_primary_write_allowed()
                        and service.is_cookie_generation_current(account_id, cookie_id))

            failure = None
            try:
                prepared = await client.prepare_request(
                    prompt="Reply with exact word PONG only.", model=model, max_tokens=512, ctx=ctx
                )
                if not current():
                    raise StaleSessionError("节点角色或账号凭据已变更")
                output = await client.generate_content(model=model, prepared=prepared)
                reply = output.text.strip()
                if "PONG" not in reply.upper():
                    raise TransportError("测活未收到预期回复 PONG")
            except Exception as exc:
                failure = exc
            result["latency_ms"] = round((time.monotonic() - started) * 1000)
            if isinstance(failure, StaleSessionError) or not current():
                result.update(status_code=409, error="节点角色或账号凭据已变更")
            elif failure is not None:
                status = _record_pong_failure(rotator, account_id, model, failure)
                result.update(status_code=status, error=str(failure))
            else:
                stats = rotator.get_account_stats(account_id)
                now = time.time()
                if stats and (
                    stats.session_expired
                    or stats.verification_required
                    or (stats.restricted_until <= now and any(
                        daily.cooldown_until > now for daily in stats.daily_models.values()
                    ))
                ):
                    rotator.clear_cooldown(account_id, clear_auth_flags=True)
                rotator.mark_auth_verified(account_id)
                result.update(ok=True, status_code=200, reply=reply)
            return result

    results = await asyncio.gather(*(probe(key) for key in dict.fromkeys(account_ids)))
    rows = rotator.get_account_rows()
    for result in results:
        row = rows.get(str(result["account_id"]), {})
        result["health_state"] = row.get("health_state", "unknown")
    return results


@router.post("/probe-pong")
async def probe_accounts_pong(
    body: ProbePongRequest | None = None,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, object]:
    ids = body.account_ids if body else None
    if ids is None:
        ids = [acc.id for acc in account_service.list_accounts() if acc.enabled]
    results = await _probe_pong(ids, account_service, runtime_state)
    return {"ok": all(item["ok"] for item in results), "results": results}


@router.post("/{account_id}/probe-pong")
async def probe_account_pong(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, object]:
    return (await _probe_pong([account_id], account_service, runtime_state))[0]


@router.post("/{account_id}/activate", response_model=AccountResponse)
async def activate_account(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> AccountResponse:
    """切换到指定账号。"""
    gateway_session = runtime_state.client.session if runtime_state.client else None

    if gateway_session is None:
        raise HTTPException(status_code=503, detail="服务未就绪")

    account = await account_service.activate_account(account_id, gateway_session, persist=True)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在或切换失败")
    if runtime_state.rotator:
        runtime_state.rotator.add_account(account.id)
        runtime_state.rotator.clear_cooldown(account.id)
    log.info("激活账号: id=%s, name=%s", account.id, account.name)
    return to_account_response(account)


def _google_operation(handler):
    """Stop an account mutation if the gate closes before or during a probe."""
    @wraps(handler)
    async def guarded(*args, **kwargs):
        try:
            require_egress()
            return await handler(*args, **kwargs)
        except EgressBlocked as exc:
            raise HTTPException(503, detail=str(exc)) from exc
    return guarded


async def _detect_account(service, account_id, *, email):
    acc = service.get_account(account_id)
    if not acc:
        raise HTTPException(404, detail="账号不存在")
    probe = TierProbe.start(acc)
    cookies = load_cookies_from_auth_file(service.get_account_auth_path(account_id))
    if cookies:
        address = await probe_account_email(cookies, auth_user=probe.auth_user) if email else None
        tier = await probe_account_benefit_tier(cookies, auth_user=probe.auth_user, default=None)
        if address and probe.current(service._store):
            service.update_account_email(account_id, address)
        probe.apply(service._store, get_runtime_state().rotator, tier)
    updated = service.get_account(account_id)
    if not updated:
        raise HTTPException(404, detail="账号不存在")
    return to_account_response(updated)


@router.post("/{account_id}/detect-email", response_model=AccountResponse)
@_google_operation
async def detect_account_email(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    return await _detect_account(account_service, account_id, email=True)


@router.post("/{account_id}/detect-tier", response_model=AccountResponse)
@_google_operation
async def detect_account_tier(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    return await _detect_account(account_service, account_id, email=False)


@router.post("/{account_id}/rotate-cookies")
@_google_operation
async def rotate_account_cookies(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, object]:
    if not account_service.get_account(account_id):
        raise HTTPException(404, detail="账号不存在")
    gateway_session = runtime_state.client.session if runtime_state.client else None
    res = await account_service.rotate_account_cookies(account_id, gateway_session)
    ok = bool(res.get("ok"))
    if ok and runtime_state.rotator:
        runtime_state.rotator.clear_cooldown(account_id)
    return {"ok": ok, "account_id": account_id, "status": res.get("status", 0),
            "updated": res.get("updated", []), "skipped": res.get("skipped"), "error": res.get("error")}


async def _replace_deleted_account(service, state):
    remaining = service.list_accounts()
    path = None
    if remaining:
        service.set_active_account(remaining[0].id)
        path = service.get_account_auth_path(remaining[0].id)
    if state.client and state.client.session is not None:
        await state.client.session.switch_auth(str(path) if path else None)


@router.delete("/{account_id}")
async def delete_account(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, bool]:
    """删除账号。"""
    active_account = account_service.get_active_account()
    is_active = active_account is not None and active_account.id == account_id

    success = account_service.delete_account(account_id)
    if not success:
        raise HTTPException(status_code=404, detail="账号不存在")

    if runtime_state.rotator:
        runtime_state.rotator.remove_account(account_id)
    if is_active:
        await _replace_deleted_account(account_service, runtime_state)

    log.info("已删除账号: id=%s", account_id)
    with contextlib.suppress(Exception):
        from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

        prune_orphan_waa_workers(allow_empty=True)
    return {"ok": True}


@router.delete("/group/{cookie_id}")
async def delete_cookie_group(
    cookie_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, int]:
    """按 Cookie 组批量删除该 Cookie 下的所有子账号。"""
    active_account = account_service.get_active_account()
    active_id = active_account.id if active_account is not None else None
    active_deleted = False

    accounts = account_service.list_accounts()
    deleted_count = 0
    rotator = runtime_state.rotator
    for a in accounts:
        acc_cid = getattr(a, "cookie_id", None) or f"cookie_{a.created_at[:16]}"
        if acc_cid == cookie_id:
            if a.id == active_id:
                active_deleted = True
            if account_service.delete_account(a.id):
                deleted_count += 1
                if rotator:
                    rotator.remove_account(a.id)
                log.info("已删除子账号: cookie_id=%s, id=%s", cookie_id, a.id)

    if active_deleted:
        await _replace_deleted_account(account_service, runtime_state)

    with contextlib.suppress(Exception):
        from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

        prune_orphan_waa_workers(allow_empty=True)
    return {"deleted": deleted_count}


@router.put("/{account_id}", response_model=AccountResponse)
async def update_account(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    req: UpdateAccountRequest = Body(...),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """更新账号名称。"""
    account = account_service.update_account(account_id, req.name)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    log.info("账号名称已更新: id=%s, name=%s", account.id, req.name)
    return to_account_response(account)


@router.post("/{account_id}/toggle", response_model=AccountResponse)
async def toggle_account(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    req: ToggleAccountRequest = Body(default_factory=ToggleAccountRequest),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """切换单个账号的使能状态 (Enabled/Disabled)。"""
    active_before = account_service.get_active_account()
    was_active = active_before is not None and active_before.id == account_id
    account = account_service.toggle_account_enabled(account_id, req.enabled)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在")

    # 如果刚好关闭了当前活跃账号，顺延切到下一个可用账号
    if was_active and not account.enabled:
        from aistudio_api.application.account_orchestrator import try_switch_account

        await try_switch_account(failed_account_id=account_id)
    log.info("账号状态已切换: id=%s, enabled=%s", account.id, account.enabled)
    return to_account_response(account)


@router.put("/{account_id}/group", response_model=AccountResponse)
async def update_account_group(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    req: UpdateGroupRequest = Body(...),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """更新账号所属业务分组。"""
    account = account_service.update_account_group(account_id, req.group)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    log.info("账号分组已更新: id=%s, group=%s", account.id, account.group)
    return to_account_response(account)


@router.put("/{account_id}/notes", response_model=AccountResponse)
async def update_account_notes(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    req: UpdateNotesRequest = Body(...),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """更新账号备注。"""
    account = account_service.update_account_notes(account_id, req.notes)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    return to_account_response(account)


@router.get("/groups/list", response_model=list[str])
async def list_groups(
    account_service: AccountService = Depends(get_account_service),
) -> list[str]:
    """列出当前存在的所有分组名称。"""
    return account_service.list_groups()


@router.post("/groups/{group_name}/toggle")
async def batch_toggle_group(
    group_name: str,
    enabled: bool = Body(..., embed=True),
    account_service: AccountService = Depends(get_account_service),
) -> dict[str, object]:
    """按分组批量启用或停用账号。"""
    active_before = account_service.get_active_account()
    updated = account_service.batch_toggle_group(group_name, enabled)
    if active_before and active_before.group == group_name and not enabled:
        from aistudio_api.application.account_orchestrator import try_switch_account

        await try_switch_account(failed_account_id=active_before.id)
    return {"ok": True, "count": len(updated), "group": group_name, "enabled": enabled}


# ─── 预设方案 (Presets) REST 路由 ───
@router.get("/presets/list", response_model=list[PresetResponse])
async def list_presets(
    account_service: AccountService = Depends(get_account_service),
) -> list[PresetResponse]:
    """获取所有可用预设方案列表。"""
    presets = account_service.list_presets()
    return [PresetResponse.model_validate(p.to_dict()) for p in presets]


@router.post("/presets", response_model=PresetResponse)
async def create_preset(
    req: CreatePresetRequest,
    account_service: AccountService = Depends(get_account_service),
) -> PresetResponse:
    """创建自定义预设方案。"""
    from aistudio_api.infrastructure.account.account_store import AccountPreset
    fields = req.model_dump()
    fields["name"] = req.name.strip() or "自定义方案"
    preset = AccountPreset(id=f"preset_{secrets.token_hex(4)}", is_system=False, **fields)
    saved = account_service.save_preset(preset)
    return PresetResponse.model_validate(saved.to_dict())


@router.post("/presets/snapshot", response_model=PresetResponse)
async def create_snapshot_preset(
    req: SnapshotPresetRequest,
    account_service: AccountService = Depends(get_account_service),
) -> PresetResponse:
    """将当前所有启用账号一键快照保存为新预设方案。"""
    saved = account_service.create_snapshot_preset(req.name, req.description)
    log.info("已创建预设快照: name=%s, id=%s", saved.name, saved.id)
    return PresetResponse.model_validate(saved.to_dict())


@router.delete("/presets/{preset_id}")
async def delete_preset(
    preset_id: str,
    account_service: AccountService = Depends(get_account_service),
) -> dict[str, bool]:
    """删除自定义预设方案。"""
    try:
        ok = account_service.delete_preset(preset_id)
        if not ok:
            raise HTTPException(status_code=404, detail="预设方案不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/presets/{preset_id}/apply", response_model=ApplyPresetResponse)
async def apply_preset(
    preset_id: str,
    account_service: AccountService = Depends(get_account_service),
) -> ApplyPresetResponse:
    """一键应用预设方案，原子切换账号使能状态。"""
    try:
        preset, en_ids, dis_ids = account_service.apply_preset(preset_id)
        # 检查当前活跃账号是否有效，若失效则顺延切换
        active_acc = account_service.get_active_account()
        from aistudio_api.application.account_orchestrator import try_switch_account

        if not active_acc or not active_acc.enabled or active_acc.id in dis_ids:
            await try_switch_account(
                failed_account_id=active_acc.id if active_acc else None
            )
        else:
            await try_switch_account()

        log.info("已应用预设: name=%s, 启用=%d, 停用=%d", preset.name, len(en_ids), len(dis_ids))
        return ApplyPresetResponse(
            ok=True, preset_id=preset.id, preset_name=preset.name,
            enabled_count=len(en_ids), disabled_count=len(dis_ids),
            enabled_account_ids=en_ids, disabled_account_ids=dis_ids,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


async def _save_import(service, state, item, name, *, account_id=None):
    storage = parse_cookie_string(item.cookies)
    records = storage.get("cookies")
    if not isinstance(records, list) or not records:
        return None, 0
    cookies = {str(c["name"]): str(c.get("value") or "") for c in records if isinstance(c, dict) and c.get("name")}
    user = item.auth_user or "0"
    email = item.email or await probe_account_email(cookies, auth_user=user)
    checked_at = time.time()
    tier = None if item.tier else await probe_account_benefit_tier(cookies, auth_user=user, default=None)
    require_egress()
    account = save_imported_account(
        service, getattr(state, "rotator", None), name=name, email=email, storage_state=storage,
        account_id=account_id, auth_user=user, cookie_id=f"cookie_{secrets.token_hex(4)}",
        tier=item.tier or tier or "Free", checked_at=checked_at if tier else None,
    )
    return account, len(records)


@router.post("/import-cookies", response_model=ImportCookiesResponse)
@_google_operation
async def import_cookies(
    req: ImportCookiesRequest,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ImportCookiesResponse:
    raw = req.cookies.strip()
    parsed = None
    if raw.startswith(("{", "[")):
        with contextlib.suppress(ValueError):
            parsed = json.loads(raw)
    items = parsed.get("accounts") if isinstance(parsed, dict) else parsed
    if isinstance(items, list) and items and isinstance(items[0], dict) and "cookies" in items[0]:
        bundle = await import_bundle(ImportBundleRequest(content=raw), account_service, runtime_state)
        return ImportCookiesResponse(
            account_id=bundle.accounts[0].id if bundle.accounts else "bundle",
            name=f"已成功批量导入 {bundle.imported_count} 个账号", cookie_count=bundle.imported_count,
        )
    if isinstance(parsed, dict):
        if req.auth_user == "0":
            req.auth_user = str(parsed.get("authUser") or "0")
        tiers = {"TIER1": "Pro", "TIER2": "Ultra", "TIER0": "Free"}
        req.tier = req.tier or tiers.get(str(parsed.get("g1Tier")).upper())
        if not req.email and parsed.get("email"):
            req.email = str(parsed["email"])
    had_active = account_service.get_active_account() is not None
    name = req.name or (f"Google Account (u/{req.auth_user})" if req.auth_user != "0" else "导入的账号")
    account, count = await _save_import(account_service, runtime_state, req, name, account_id=req.account_id)
    if not account:
        raise HTTPException(400, detail="未解析到有效 cookie")
    await finish_import(account_service, runtime_state, [account], had_active)
    return ImportCookiesResponse(
        account_id=account.id, name=account.name, cookie_count=count, auth_user=account.auth_user, tier=account.tier,
    )


@router.get("/cdp-status")
async def cdp_status() -> dict[str, object]:
    """检查浏览器调试端口是否可用（自动抓 Cookie 的前提）。"""
    from aistudio_api.infrastructure.browser import cdp_client

    return cdp_client.status()


class CdpImportRequest(BaseModel):
    email: str | None = None
    auth_user: str = "0"
    name: str | None = None


@router.post("/cdp-import", response_model=ImportCookiesResponse)
@_google_operation
async def cdp_import(
    req: CdpImportRequest | None = Body(default=None),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ImportCookiesResponse:
    """通过启用远程调试的浏览器导入账号。"""
    from aistudio_api.infrastructure.browser import cdp_client

    ok, detail = cdp_client.is_available()
    if not ok:
        raise HTTPException(503, detail={
            "message": f"浏览器调试端口不可用：{detail}", "hint": cdp_client.status().get("hint"), "type": "cdp_unavailable",
        })
    try:
        cookies = await cdp_client.read_cookies_async()
    except cdp_client.CDPError as exc:
        raise HTTPException(502, detail={"message": f"读取浏览器 Cookie 失败：{exc}", "type": "cdp_error"}) from exc
    if not cookies:
        raise HTTPException(400, detail={
            "message": "调试端口里没读到任何 Google Cookie，可能这个浏览器还没登录 aistudio.google.com",
            "type": "cdp_no_cookies",
        })
    names = {str(c.get("name") or "") for c in cookies}
    if not ({"__Secure-1PSID", "SID", "__Secure-3PSID"} & names):
        raise HTTPException(400, detail={
            "message": "读到 Cookie 但缺少登录凭据（__Secure-1PSID / SID），请在这个浏览器里登录 AI Studio",
            "type": "cdp_not_logged_in",
        })
    payload = ImportCookiesRequest(cookies=json.dumps(cookies, ensure_ascii=False), **(req.model_dump() if req else {}))
    return await import_cookies(payload, account_service, runtime_state)


@router.post("/reload")
async def reload_accounts(
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, object]:
    """从磁盘安全重载账号注册表与预设，同步更新内存调度器、自愈过期隔离标记并清理孤儿 Worker。"""
    from aistudio_api.infrastructure.account.cookie_parser import (
        probe_account_benefit_strict,
    )
    from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

    prev_meta = {a.id: a.cookie_id for a in account_service.list_accounts()}
    res = account_service.reload_from_disk()
    accounts = account_service.list_accounts()
    current_ids = {a.id for a in accounts}
    rotator = getattr(runtime_state, "rotator", None)
    revived_ids: list[str] = []
    if rotator is not None:
        existing_stats = getattr(rotator, "_stats", {})
        for stale_id in list(existing_stats.keys()):
            if stale_id not in current_ids:
                rotator.remove_account(stale_id)
        for acc in accounts:
            rotator.add_account(acc.id)
            if egress_blocked():
                continue
            changed = acc.id not in prev_meta or acc.cookie_id != prev_meta[acc.id]
            if not changed:
                st = rotator.get_account_stats(acc.id)
                if not (acc.enabled and st and st.session_expired and not st.verification_required):
                    continue
                cookies = load_cookies_from_auth_file(account_service.get_account_auth_path(acc.id))
                if not cookies:
                    continue
                probe = TierProbe.start(acc)
                result = await probe_account_benefit_strict(cookies, auth_user=probe.auth_user)
                if not (result.alive and result.status_code == 200 and probe.current(account_service._store)):
                    continue
                probe.apply(account_service._store, rotator, result.confirmed_tier)
            rotator.clear_cooldown(acc.id, clear_auth_flags=True)
            revived_ids.append(acc.id)
    with contextlib.suppress(Exception):
        prune_orphan_waa_workers()
    client_obj = getattr(runtime_state, "client", None)
    session = client_obj.session if client_obj is not None else None
    active = account_service.get_active_account()
    if session is not None:
        if active is not None:
            auth_path = account_service.get_account_auth_path(active.id)
            ctx = getattr(session, "active_context", None)
            if auth_path is not None and str(getattr(ctx, "auth_file", "") or "") != str(auth_path):
                await session.switch_auth(str(auth_path))
        else:
            await session.switch_auth(None)
    if isinstance(res, dict) and revived_ids:
        res = {**res, "revived_account_ids": revived_ids}
    return res


@router.post("/probe-import", response_model=ProbeAndImportResponse)
@_google_operation
async def probe_and_import(
    req: ProbeAndImportRequest,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ProbeAndImportResponse:
    from aistudio_api.infrastructure.account.cookie_parser import (
        calculate_sapisid_hash,
        parse_raw_cookies,
        probe_account_benefit_tier,
        probe_account_email,
        probe_google_accounts_infinite,
        verify_makersuite_auth,
    )

    had_active = account_service.get_active_account() is not None
    index = (req.auth_user or "").strip()
    hint = (req.email or "").strip().lower() or None
    cookies = parse_raw_cookies(req.cookies)
    if not cookies:
        raise HTTPException(400, detail="未能解析出有效的 Google Cookie")
    if index and not index.isdigit():
        raise HTTPException(400, detail="Google 账号序号必须是非负整数")
    probed = [] if index else await probe_google_accounts_infinite(req.cookies)
    if not probed and (index or calculate_sapisid_hash(cookies)):
        user = index or "0"
        alive, code, _ = await verify_makersuite_auth(cookies, auth_user=user)
        if alive:
            email = hint or await probe_account_email(cookies, auth_user=user)
            checked_at = time.time()
            tier = await probe_account_benefit_tier(cookies, auth_user=user, default=None)
            probed = [{"auth_user": user, "status_code": code, "email": email, "tier": tier,
                       "tier_checked_at": checked_at if tier else None}]
        elif index:
            raise HTTPException(400, detail=f"指定序号 u/{index} 登录凭据无效或已过期 (HTTP {code})")
    elif len(probed) == 1 and hint and not probed[0].get("email"):
        probed[0]["email"] = hint
    if not probed:
        raise HTTPException(400, detail="未探测到有效已登录 Google 账号")

    require_egress()
    metas = save_probed_accounts(
        account_service, getattr(runtime_state, "rotator", None), probed, parse_cookie_string(req.cookies),
        prefix=req.name_prefix.strip() if req.name_prefix else "Google Account",
        cookie_id=f"cookie_{secrets.token_hex(4)}",
    )
    await finish_import(account_service, runtime_state, metas, had_active)
    return ProbeAndImportResponse(imported_count=len(metas), accounts=[to_account_response(a) for a in metas])


def _bundle_items(req: ImportBundleRequest) -> list[BundleAccountItem]:
    from aistudio_api.config import resolve_data_dir

    if req.accounts:
        return req.accounts
    text = req.content
    if not text and req.file_path:
        path = Path(req.file_path).expanduser().resolve()
        if not path.is_relative_to(resolve_data_dir().resolve()):
            raise HTTPException(403, detail="仅允许读取数据目录内的 Bundle 文件，禁止访问数据目录外的路径")
        if not path.is_file():
            raise HTTPException(404, detail=f"文件不存在: {path}")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            raise HTTPException(400, detail=f"读取或解析文件失败: {exc}") from exc
    if not text:
        raise HTTPException(400, detail="请提供 accounts 列表、content JSON 文本或 file_path 本地文件路径")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise HTTPException(400, detail=f"JSON 内容解析失败: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("accounts") or data.get("profiles")
    return [
        BundleAccountItem(
            name=str(item.get("name") or ""), cookies=str(item["cookies"]),
            email=str(item["email"]) if item.get("email") else None,
            auth_user=str(item.get("auth_user") or item.get("authUser") or "0"),
            tier=str(item.get("tier") or item.get("g1Tier") or ""),
        )
        for item in (data if isinstance(data, list) else []) if isinstance(item, dict) and item.get("cookies")
    ]


@router.post("/import-bundle", response_model=ImportBundleResponse)
@_google_operation
async def import_bundle(
    req: ImportBundleRequest,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ImportBundleResponse:
    items = _bundle_items(req)
    if not items:
        raise HTTPException(400, detail="未解析到任何包含有效 cookies 的账号条目")
    had_active = account_service.get_active_account() is not None
    accounts = []
    for idx, item in enumerate(items, 1):
        name = item.name or ("Google Account" if req.accounts else f"Account {idx}")
        account, _ = await _save_import(account_service, runtime_state, item, name)
        if account:
            accounts.append(to_account_response(account))
    await finish_import(account_service, runtime_state, accounts, had_active, select=True)
    return ImportBundleResponse(imported_count=len(accounts), accounts=accounts)
