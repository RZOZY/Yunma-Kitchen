"""账号管理路由。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import TYPE_CHECKING

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path as FastApiPath,
    Request,
)
from pydantic import BaseModel, Field

from aistudio_api.api.dependencies import (
    get_account_service,
    get_runtime_state,
)
from aistudio_api.application.api_service_gemini import classify_gemini_error_payload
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
from aistudio_api.infrastructure.gateway.session import SessionContext
from aistudio_api.infrastructure.utils.common import mask_email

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
            model = "gemini-4-carbon" if "ultra" in acc.tier.lower() else "gemini-3.1-pro-preview"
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
                    prompt="Reply with exact word PONG only.", model=model, max_tokens=16, ctx=ctx
                )
                if not current():
                    raise StaleSessionError("节点角色或账号凭据已变更")
                output = await client.generate_content(model=model, prepared=prepared)
                reply = output.text.strip()
                if reply.strip(" .!\n\r\t\"'").upper() != "PONG":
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


@router.post("/{account_id}/detect-email", response_model=AccountResponse)
async def detect_account_email(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """自动获取并更新指定账号的真实邮箱与订阅等级。"""
    acc = account_service.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")

    target_auth = account_service.get_account_auth_path(account_id)
    email: str | None = None
    detected_tier: str | None = None

    if target_auth:
        try:
            cookie_dict = load_cookies_from_auth_file(target_auth)
            if cookie_dict:
                email = await probe_account_email(
                    cookie_dict, auth_user=acc.auth_user or "0"
                )
                http_tier = await probe_account_benefit_tier(
                    cookie_dict, auth_user=acc.auth_user or "0", default=None
                )
                if http_tier:
                    detected_tier = (
                        "Ultra_20X"
                        if acc.tier == "Ultra_20X" and http_tier == "Ultra"
                        else http_tier
                    )
        except Exception as e:
            log.debug("探测账号 %s 邮箱/等级失败: %s", account_id, e)
    if email:
        account_service.update_account_email(account_id, email)
        log.info("更新账号邮箱: id=%s, email=%s", account_id, mask_email(email))

    if detected_tier:
        account_service.update_account_tier(account_id, detected_tier)
        log.info("更新账号订阅等级: id=%s, tier=%s", account_id, detected_tier)
    acc = account_service.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")
    return to_account_response(acc)


@router.post("/{account_id}/detect-tier", response_model=AccountResponse)
async def detect_account_tier(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
) -> AccountResponse:
    """探测并更新指定账号的订阅权益等级 (Free / Pro / Ultra / Plus)。"""
    acc = account_service.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")

    detected_tier: str | None = None
    target_auth = account_service.get_account_auth_path(account_id)
    if target_auth:
        try:
            cookie_dict = load_cookies_from_auth_file(target_auth)
            if cookie_dict:
                probed_tier = await probe_account_benefit_tier(
                    cookie_dict, auth_user=acc.auth_user or "0", default=None
                )
                if probed_tier:
                    detected_tier = (
                        "Ultra_20X"
                        if acc.tier == "Ultra_20X" and probed_tier == "Ultra"
                        else probed_tier
                    )
        except Exception as e:
            log.debug("探测账号 %s 订阅等级失败: %s", account_id, e)

    if detected_tier:
        account_service.update_account_tier(account_id, detected_tier)
        log.info("更新账号订阅等级: id=%s, tier=%s", account_id, detected_tier)
    acc = account_service.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")
    return to_account_response(acc)


@router.post("/{account_id}/rotate-cookies")
async def rotate_account_cookies(
    account_id: str = FastApiPath(..., pattern=r"^[a-zA-Z0-9_\-\.@]+$"),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, object]:
    """手动触发指定账号及其同源子账号的 Google Cookie 轮换续期。"""
    acc = account_service.get_account(account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")
    gateway_session = runtime_state.client.session if runtime_state.client else None
    res = await account_service.rotate_account_cookies(account_id, gateway_session)
    ok = bool(res.get("ok"))
    if ok and runtime_state.rotator:
        runtime_state.rotator.clear_cooldown(account_id)
    return {
        "ok": ok,
        "account_id": account_id,
        "status": res.get("status", 0),
        "updated": res.get("updated", []),
        "skipped": res.get("skipped"),
        "error": res.get("error"),
    }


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
        remaining_accounts = account_service.list_accounts()
        new_active = remaining_accounts[0] if remaining_accounts else None
        gateway_session = runtime_state.client.session if runtime_state.client else None
        if new_active is not None:
            account_service.set_active_account(new_active.id)
            if gateway_session is not None:
                new_auth_path = account_service.get_account_auth_path(new_active.id)
                await gateway_session.switch_auth(
                    str(new_auth_path) if new_auth_path else None
                )
        else:
            if gateway_session is not None:
                await gateway_session.switch_auth(None)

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
        remaining_accounts = account_service.list_accounts()
        new_active = remaining_accounts[0] if remaining_accounts else None
        gateway_session = runtime_state.client.session if runtime_state.client else None
        if new_active is not None:
            account_service.set_active_account(new_active.id)
            if gateway_session is not None:
                new_auth_path = account_service.get_account_auth_path(new_active.id)
                await gateway_session.switch_auth(
                    str(new_auth_path) if new_auth_path else None
                )
        else:
            if gateway_session is not None:
                await gateway_session.switch_auth(None)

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
    import secrets

    from aistudio_api.infrastructure.account.account_store import AccountPreset

    pid = f"preset_{secrets.token_hex(4)}"
    preset = AccountPreset(
        id=pid,
        name=req.name.strip() or "自定义方案",
        description=req.description.strip(),
        action=req.action,
        account_ids=req.account_ids,
        target_tiers=req.target_tiers,
        target_groups=req.target_groups,
        is_system=False,
    )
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

        log.info(
            "已应用预设: name=%s, 启用=%d, 停用=%d",
            preset.name,
            len(en_ids),
            len(dis_ids),
        )
        return ApplyPresetResponse(
            ok=True,
            preset_id=preset.id,
            preset_name=preset.name,
            enabled_count=len(en_ids),
            disabled_count=len(dis_ids),
            enabled_account_ids=en_ids,
            disabled_account_ids=dis_ids,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/import-cookies", response_model=ImportCookiesResponse)
async def import_cookies(
    req: ImportCookiesRequest,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ImportCookiesResponse:
    """从 Cookie 导入账号（支持 JSON 数组、Netscape、KV 或 JSON 对象）。"""
    raw_text = req.cookies.strip()
    if raw_text.startswith(("{", "[")):
        with contextlib.suppress(Exception):
            parsed_json = json.loads(raw_text)
            # Check if this is a multi-account bundle
            bundle_list: list[object] | None = None
            if (
                isinstance(parsed_json, dict)
                and "accounts" in parsed_json
                and isinstance(parsed_json["accounts"], list)
            ):
                bundle_list = parsed_json["accounts"]
            elif (
                isinstance(parsed_json, list)
                and len(parsed_json) > 0
                and isinstance(parsed_json[0], dict)
                and "cookies" in parsed_json[0]
            ):
                bundle_list = parsed_json

            if bundle_list:
                bundle_req = ImportBundleRequest(
                    accounts=[
                        BundleAccountItem(
                            name=str(a.get("name") or "Google Account"),
                            email=a.get("email")
                            if isinstance(a.get("email"), str)
                            else None,
                            cookies=str(a.get("cookies") or ""),
                            auth_user=str(
                                a.get("auth_user") or a.get("authUser") or "0"
                            ),
                            tier=str(a.get("tier") or a.get("g1Tier") or "Free"),
                        )
                        for a in bundle_list
                        if isinstance(a, dict) and a.get("cookies")
                    ]
                )
                bundle_res = await import_bundle(
                    bundle_req, account_service, runtime_state
                )
                first_id = (
                    bundle_res.accounts[0].id if bundle_res.accounts else "bundle"
                )
                return ImportCookiesResponse(
                    account_id=first_id,
                    name=f"已成功批量导入 {bundle_res.imported_count} 个账号",
                    cookie_count=bundle_res.imported_count,
                    auth_user="0",
                )

            # Single account JSON export
            if isinstance(parsed_json, dict):
                if "authUser" in parsed_json and req.auth_user == "0":
                    req.auth_user = str(parsed_json["authUser"])
                if "g1Tier" in parsed_json and not req.tier:
                    tm_tier = str(parsed_json["g1Tier"]).upper()
                    if tm_tier == "TIER1":
                        req.tier = "Pro"
                    elif tm_tier == "TIER2":
                        req.tier = "Ultra"
                    elif tm_tier == "TIER0":
                        req.tier = "Free"
                if "email" in parsed_json and not req.email:
                    req.email = str(parsed_json["email"])
    had_active_account = account_service.get_active_account() is not None
    storage_state = parse_cookie_string(req.cookies)
    raw_cookies = storage_state.get("cookies")
    cookie_list: list[dict[str, object]] = (
        raw_cookies if isinstance(raw_cookies, list) else []
    )
    cookie_count = len(cookie_list)

    if cookie_count == 0:
        raise HTTPException(status_code=400, detail="未解析到有效 cookie")

    name = req.name or (
        f"Google Account (u/{req.auth_user})" if req.auth_user != "0" else "导入的账号"
    )

    import secrets

    cid = f"cookie_{secrets.token_hex(4)}"
    detected_email = req.email
    detected_tier = req.tier
    if not detected_email or not detected_tier:
        raw_cookies_list = storage_state.get("cookies")
        if isinstance(raw_cookies_list, list):
            cookie_dict = {
                str(c.get("name") or ""): str(c.get("value") or "")
                for c in raw_cookies_list
                if isinstance(c, dict) and c.get("name")
            }
            if cookie_dict:
                if not detected_email:
                    with contextlib.suppress(Exception):
                        detected_email = await probe_account_email(
                            cookie_dict, auth_user=req.auth_user or "0"
                        )
                if not detected_tier:
                    with contextlib.suppress(Exception):
                        probed = await probe_account_benefit_tier(
                            cookie_dict, auth_user=req.auth_user or "0"
                        )
                        if probed and probed != "Free":
                            detected_tier = probed
    detected_tier = detected_tier or "Free"
    account = account_service.save_account_from_cookies(
        name=name,
        email=detected_email,
        storage_state=storage_state,
        account_id=req.account_id,
        auth_user=req.auth_user or "0",
        cookie_id=cid,
        tier=detected_tier,
    )
    if runtime_state.rotator:
        runtime_state.rotator.add_account(account.id)
        runtime_state.rotator.clear_cooldown(account.id, clear_auth_flags=True)
    gateway_session = runtime_state.client.session if runtime_state.client else None
    active_acc = account_service.get_active_account()
    if gateway_session is not None and (
        not had_active_account or (active_acc and active_acc.id == account.id)
    ):
        await account_service.activate_account(account.id, gateway_session)
    from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

    with contextlib.suppress(OSError):
        prune_orphan_waa_workers()
    return ImportCookiesResponse(
        account_id=account.id,
        name=account.name,
        cookie_count=cookie_count,
        auth_user=account.auth_user,
        tier=account.tier,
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
async def cdp_import(
    req: CdpImportRequest | None = Body(default=None),
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ImportCookiesResponse:
    """通过 CDP 从浏览器读 Cookie 并导入账号（全自动，不用手动导出）。

    前提：浏览器带 `--remote-debugging-port=9222` 启动（用 `tools/edge-debug.ps1`）。
    """
    from aistudio_api.infrastructure.browser import cdp_client

    ok, detail = cdp_client.is_available()
    if not ok:
        raise HTTPException(
            status_code=503,
            detail={
                "message": f"浏览器调试端口不可用：{detail}",
                "hint": cdp_client.status().get("hint"),
                "type": "cdp_unavailable",
            },
        )

    try:
        cookies = await cdp_client.read_cookies_async()
    except cdp_client.CDPError as exc:
        raise HTTPException(
            status_code=502,
            detail={"message": f"读取浏览器 Cookie 失败：{exc}", "type": "cdp_error"},
        ) from exc

    if not cookies:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "调试端口里没读到任何 Google Cookie，可能这个浏览器还没登录 aistudio.google.com",
                "type": "cdp_no_cookies",
            },
        )

    names = {str(c.get("name") or "") for c in cookies}
    if not ({"__Secure-1PSID", "SID", "__Secure-3PSID"} & names):
        raise HTTPException(
            status_code=400,
            detail={
                "message": "读到 Cookie 但缺少登录凭据（__Secure-1PSID / SID），请在这个浏览器里登录 AI Studio",
                "type": "cdp_not_logged_in",
            },
        )

    log.info("CDP 抓取到 %d 个 Google Cookie，开始导入", len(cookies))
    payload = ImportCookiesRequest(
        cookies=json.dumps(cookies, ensure_ascii=False),
        name=(req.name if req else None),
        email=(req.email if req else None),
        auth_user=(req.auth_user if req else "0") or "0",
    )
    return await import_cookies(payload, account_service, runtime_state)


@router.post("/reload")
async def reload_accounts(
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> dict[str, object]:
    """从磁盘安全重载账号注册表与预设，同步更新内存调度器、自愈过期隔离标记并清理孤儿 Worker。"""
    from aistudio_api.infrastructure.account.cookie_parser import (
        verify_makersuite_auth,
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
            if acc.id not in prev_meta or acc.cookie_id != prev_meta[acc.id]:
                rotator.clear_cooldown(acc.id, clear_auth_flags=True)
                revived_ids.append(acc.id)
                continue
            st = rotator.get_account_stats(acc.id)
            if acc.enabled and st is not None and st.session_expired and not st.verification_required:
                auth_path = account_service.get_account_auth_path(acc.id)
                if auth_path is not None and auth_path.is_file():
                    with contextlib.suppress(Exception):
                        cdict = load_cookies_from_auth_file(auth_path)
                        if cdict:
                            generation = acc.cookie_id
                            alive, code, _ = await verify_makersuite_auth(
                                cdict, auth_user=acc.auth_user or "0"
                            )
                            if alive and code == 200 and account_service.is_cookie_generation_current(acc.id, generation):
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
async def probe_and_import(
    req: ProbeAndImportRequest,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ProbeAndImportResponse:
    """探测 Cookie 中的多个已登录账号并批量导入（支持指定 /u/ 序号与本地 DOM 邮箱直传）。"""
    from aistudio_api.infrastructure.account.cookie_parser import (
        calculate_sapisid_hash,
        parse_cookie_string,
        parse_raw_cookies,
        probe_account_benefit_tier,
        probe_account_email,
        probe_google_accounts_infinite,
        verify_makersuite_auth,
    )

    had_active_account = account_service.get_active_account() is not None
    explicit_au = (req.auth_user or "").strip()
    hint_email = (req.email or "").strip().lower() or None
    cookie_dict = parse_raw_cookies(req.cookies)
    if not cookie_dict:
        raise HTTPException(status_code=400, detail="未能解析出有效的 Google Cookie")

    probed: list[dict[str, object]] = []
    if explicit_au != "":
        if not explicit_au.isdigit():
            raise HTTPException(status_code=400, detail="Google 账号序号必须是非负整数")
        alive, rpc_code, _ = await verify_makersuite_auth(cookie_dict, auth_user=explicit_au)
        if not alive:
            raise HTTPException(status_code=400, detail=f"指定序号 u/{explicit_au} 登录凭据无效或已过期 (HTTP {rpc_code})")
        em = hint_email
        if not em:
            with contextlib.suppress(Exception):
                em = await probe_account_email(cookie_dict, auth_user=explicit_au)
        tier = "Free"
        with contextlib.suppress(Exception):
            tier = await probe_account_benefit_tier(cookie_dict, auth_user=explicit_au) or "Free"
        probed = [{"auth_user": explicit_au, "status_code": 200, "name": f"Google Account (u/{explicit_au})", "email": em, "tier": tier}]
    else:
        probed = await probe_google_accounts_infinite(req.cookies)
        if not probed and calculate_sapisid_hash(cookie_dict):
            alive, _, _ = await verify_makersuite_auth(cookie_dict, auth_user="0")
            if alive:
                em = hint_email
                if not em:
                    with contextlib.suppress(Exception):
                        em = await probe_account_email(cookie_dict, auth_user="0")
                tier = "Free"
                with contextlib.suppress(Exception):
                    tier = await probe_account_benefit_tier(cookie_dict, auth_user="0") or "Free"
                probed = [{"auth_user": "0", "status_code": 200, "name": "Google Account (u/0)", "email": em, "tier": tier}]
        elif len(probed) == 1 and hint_email and not probed[0].get("email"):
            probed[0]["email"] = hint_email

    if not probed:
        raise HTTPException(status_code=400, detail="未探测到有效已登录 Google 账号")

    storage_state = parse_cookie_string(req.cookies)
    prefix = req.name_prefix.strip() if req.name_prefix else "Google Account"
    import secrets

    cid = f"cookie_{secrets.token_hex(4)}"
    metas = account_service.batch_import_accounts(
        probed_list=probed,
        storage_state=storage_state,
        prefix=prefix,
        cookie_id=cid,
    )
    rotator = getattr(runtime_state, "rotator", None)
    if rotator:
        for meta in metas:
            rotator.add_account(meta.id)
            rotator.clear_cooldown(meta.id, clear_auth_flags=True)

    client_obj = getattr(runtime_state, "client", None)
    imported_accounts = [to_account_response(account) for account in metas]

    active_account = account_service.get_active_account()
    imported_ids = {meta.id for meta in metas}
    reload_id = (
        metas[0].id
        if not had_active_account and metas
        else active_account.id
        if active_account is not None and active_account.id in imported_ids
        else None
    )
    if reload_id is not None and client_obj is not None:
        gateway_session = client_obj.session
        if gateway_session is not None:
            await account_service.activate_account(reload_id, gateway_session)
    log.info("Cookie 探活完成: 导入账号数=%d", len(imported_accounts))
    from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

    with contextlib.suppress(OSError):
        prune_orphan_waa_workers()
    return ProbeAndImportResponse(
        imported_count=len(imported_accounts),
        accounts=imported_accounts,
    )


@router.post("/import-bundle", response_model=ImportBundleResponse)
async def import_bundle(
    req: ImportBundleRequest,
    account_service: AccountService = Depends(get_account_service),
    runtime_state: RuntimeState = Depends(get_runtime_state),
) -> ImportBundleResponse:
    """批量导入多个账号的凭据 Bundle（支持传入 JSON 文本、直接解析列表或服务器本地文件路径）。"""
    import json
    import secrets
    from pathlib import Path

    from aistudio_api.infrastructure.account.cookie_parser import parse_cookie_string

    items_to_import: list[dict[str, object]] = []

    if req.accounts:
        for a in req.accounts:
            items_to_import.append(
                {
                    "name": a.name or "Google Account",
                    "email": a.email,
                    "cookies": a.cookies,
                    "auth_user": a.auth_user or "0",
                    "tier": a.tier or "Free",
                }
            )
    elif req.content:
        try:
            raw_data = json.loads(req.content)
        except Exception as e:
            raise HTTPException(
                status_code=400, detail=f"JSON 内容解析失败: {e}"
            ) from e
        if isinstance(raw_data, list):
            raw_list = raw_data
        elif isinstance(raw_data, dict):
            raw_list = raw_data.get("accounts") or raw_data.get("profiles") or []
        else:
            raw_list = []
        for item in raw_list:
            if isinstance(item, dict) and item.get("cookies"):
                items_to_import.append(item)
    elif req.file_path:
        from aistudio_api.config import resolve_data_dir

        data_root = resolve_data_dir().resolve()
        fpath = Path(req.file_path).expanduser().resolve()
        # 无论是否开启管理密码，都只允许读取数据目录内部的本地文件，防止任意路径读取。
        if not fpath.is_relative_to(data_root):
            raise HTTPException(
                status_code=403,
                detail="仅允许读取数据目录内的 Bundle 文件，禁止访问数据目录外的路径",
            )
        if not fpath.is_file():
            raise HTTPException(status_code=404, detail=f"文件不存在: {fpath}")
        try:
            raw_text = fpath.read_text(encoding="utf-8")
            raw_data = json.loads(raw_text)
        except Exception as e:
            raise HTTPException(
                status_code=400, detail=f"读取或解析文件失败: {e}"
            ) from e
        if isinstance(raw_data, list):
            raw_list = raw_data
        elif isinstance(raw_data, dict):
            raw_list = raw_data.get("accounts") or raw_data.get("profiles") or []
        else:
            raw_list = []
        for item in raw_list:
            if isinstance(item, dict) and item.get("cookies"):
                items_to_import.append(item)
    else:
        raise HTTPException(
            status_code=400,
            detail="请提供 accounts 列表、content JSON 文本或 file_path 本地文件路径",
        )

    if not items_to_import:
        raise HTTPException(
            status_code=400, detail="未解析到任何包含有效 cookies 的账号条目"
        )

    had_active_account = account_service.get_active_account() is not None
    imported_accounts: list[AccountResponse] = []
    for idx, item in enumerate(items_to_import):
        raw_cookie_str = str(item.get("cookies") or "")
        if not raw_cookie_str:
            continue
        storage_state = parse_cookie_string(raw_cookie_str)
        if not storage_state.get("cookies"):
            continue

        acc_name = str(item.get("name") or f"Account {idx + 1}")
        acc_email = str(item["email"]) if item.get("email") else None
        acc_auth_user = str(item.get("auth_user") or "0")
        acc_tier = str(item.get("tier") or "")
        if not acc_email or not acc_tier:
            raw_cookies_list = storage_state.get("cookies")
            if isinstance(raw_cookies_list, list):
                cookie_dict = {
                    str(c.get("name") or ""): str(c.get("value") or "")
                    for c in raw_cookies_list
                    if isinstance(c, dict) and c.get("name")
                }
                if cookie_dict:
                    if not acc_email:
                        with contextlib.suppress(Exception):
                            acc_email = await probe_account_email(
                                cookie_dict, auth_user=acc_auth_user
                            )
                    if not acc_tier:
                        with contextlib.suppress(Exception):
                            probed = await probe_account_benefit_tier(
                                cookie_dict, auth_user=acc_auth_user
                            )
                            if probed and probed != "Free":
                                acc_tier = probed
        acc_tier = acc_tier or "Free"
        cid = f"cookie_{secrets.token_hex(4)}"

        account = account_service.save_account_from_cookies(
            name=acc_name,
            email=acc_email,
            storage_state=storage_state,
            auth_user=acc_auth_user,
            cookie_id=cid,
            tier=acc_tier,
        )
        rotator = getattr(runtime_state, "rotator", None)
        if rotator:
            rotator.add_account(account.id)
            rotator.clear_cooldown(account.id, clear_auth_flags=True)
        imported_accounts.append(to_account_response(account))
    active_account = account_service.get_active_account()
    imported_ids = {account.id for account in imported_accounts}
    reload_id = (
        imported_accounts[0].id
        if not had_active_account and imported_accounts
        else active_account.id
        if active_account is not None and active_account.id in imported_ids
        else None
    )
    if reload_id is not None:
        account_service.set_active_account(reload_id)
        client_obj = getattr(runtime_state, "client", None)
        if client_obj is not None and client_obj.session is not None:
            await account_service.activate_account(reload_id, client_obj.session)
    log.info("批量导入完成: 导入账号数=%d", len(imported_accounts))
    from aistudio_api.infrastructure.waa.daemon import prune_orphan_waa_workers

    with contextlib.suppress(OSError):
        prune_orphan_waa_workers()
    return ImportBundleResponse(
        imported_count=len(imported_accounts),
        accounts=imported_accounts,
    )
