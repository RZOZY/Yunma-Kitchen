"""Domain errors for AI Studio interactions."""

from __future__ import annotations

import json
import re


class AistudioError(Exception):
    pass


class AuthError(AistudioError):
    pass


class ModelLockedError(AuthError):
    """The selected model requires a higher subscription tier."""


class SessionExpiredError(AuthError):
    """明确被 Google 重定向至登录页（Cookie 真正失效）。"""


class AccountVerificationRequiredError(AuthError):
    """账号被 Google 要求完成身份验证 (aistudio.google.com/verify-account)。"""


class AccountRestrictedError(AuthError):
    """账号在 AI Studio 服务受限 (servicerestricted / 地区或账户受限)。"""


class StaleSessionError(AistudioError):
    """请求持有的凭据代际已被重新导入替换，重试时不得惩罚当前账号。"""


class UltraBusyYieldToProError(AistudioError):
    """Ultra 灶台繁忙或凭证失效，回退重新选择 Pro 账号。"""


class UsageLimitExceeded(AistudioError):
    def __init__(self, message: str = "", *, quota_detail: str = "") -> None:
        super().__init__(message)
        self.quota_detail = quota_detail or message


class RequestError(AistudioError):
    def __init__(self, status: int, message: str = ""):
        self.status = status
        super().__init__(f"HTTP {status}: {message}" if message else f"HTTP {status}")


class TransportError(RuntimeError):
    """Upstream HTTP or WAA proof transport failure before completion."""


GRPC_CODE_TO_HTTP: dict[int, int] = {
    1: 499,  # CANCELLED
    2: 500,  # UNKNOWN
    3: 400,  # INVALID_ARGUMENT
    4: 504,  # DEADLINE_EXCEEDED
    5: 404,  # NOT_FOUND
    6: 409,  # ALREADY_EXISTS
    7: 403,  # PERMISSION_DENIED
    8: 429,  # RESOURCE_EXHAUSTED
    9: 400,  # FAILED_PRECONDITION
    10: 409,  # ABORTED
    11: 400,  # OUT_OF_RANGE
    12: 501,  # UNIMPLEMENTED
    13: 500,  # INTERNAL
    14: 503,  # UNAVAILABLE
    15: 500,  # DATA_LOSS
    16: 401,  # UNAUTHENTICATED
}


def parse_upstream_grpc_error(raw_response: str) -> tuple[int | None, str]:
    """Parse Google JSPB/JSON error structures into (grpc_code, message)."""
    if not raw_response:
        return None, ""
    text = raw_response.strip()

    normalized = text
    if normalized.startswith("[,"):
        normalized = "[null," + normalized[2:]

    try:
        data = json.loads(normalized)
        if isinstance(data, list):

            def _find_grpc(obj: object) -> tuple[int | None, str] | None:
                if isinstance(obj, list):
                    if (
                        len(obj) >= 2
                        and isinstance(obj[0], int)
                        and isinstance(obj[1], str)
                        and obj[1]
                    ):
                        return obj[0], obj[1]
                    for item in obj:
                        res = _find_grpc(item)
                        if res is not None:
                            return res
                elif isinstance(obj, dict):
                    err = obj.get("error")
                    if isinstance(err, dict) and "message" in err:
                        code = err.get("code")
                        return (
                            int(code) if isinstance(code, (int, float)) else None
                        ), str(err["message"])
                return None

            found = _find_grpc(data)
            if found is not None:
                return found
    except Exception:
        pass

    return None, text


def is_html_payload(text: str, content_type: str = "") -> bool:
    """检测上游响应是否为 HTML 页面（边缘风控拦截页或登录跳转页）。"""
    ct_lower = content_type.lower()
    if "text/html" in ct_lower or "application/xhtml" in ct_lower:
        return True
    head = text.lstrip()[:120].lower()
    return head.startswith(("<!doctype html", "<html"))


def is_login_redirect_payload(text: str) -> bool:
    """检测响应文本是否包含 Google 登录页或欢迎页重定向特征。"""
    lower = text[:2000].lower()
    return (
        "servicelogin" in lower
        or "accounts.google.com/v3/signin" in lower
        or "aistudio.google.com/welcome" in lower
    )


def is_account_verification_required_payload(text: str) -> bool:
    """检测上游错误是否要求账号先通过身份验证才能继续使用 Gemini API。"""
    if not text:
        return False
    lower = text.lower()
    return (
        "verificationrequired" in lower
        or "verification_required" in lower
        or "must be verified" in lower
        or "aistudio.google.com/verify-account" in lower
        or "docs/verification#verify-account" in lower
    )


# 地区限制特征：这是**代理节点**的问题，换个节点就好，跟账号本身无关。
# 绝不能因此把账号锁进冷却，否则会把「换个节点」变成「等两小时」。
_REGION_RESTRICTED_MARKERS = (
    "available-regions",
    "region not supported",
    "unsupported region",
    "unsupportedregion",
    "unsupported_region",
    "user location is not supported",
    "不支持当前出口地区或账户",
)


def is_region_restricted_payload(text: str) -> bool:
    """该失败是否由「当前出口地区不被支持」引起。"""
    if not text:
        return False
    lower = text.lower()
    return any(marker in lower for marker in _REGION_RESTRICTED_MARKERS)


def is_account_restricted_payload(text: str) -> bool:
    """检测响应或 WAA 诊断是否表明账号被 AI Studio 服务级限制拦截。

    注意：地区限制**不算**账号受限（见 :func:`is_region_restricted_payload`）。
    """
    if not text:
        return False
    lower = text.lower()
    return (
        "servicerestricted" in lower
        or "myaccount.google.com/restrictions" in lower
    )


def is_model_unlocked_error_payload(text: str) -> bool:
    message = (text or "").lower().replace("_", " ").replace("-", " ")
    return bool(re.search(
        r"未解锁.{0,12}模型|模型.{0,12}(?:未解锁|尚未解锁|需要解锁|未开放)"
        r"|(?:需要|请|需).{0,8}升级.{0,12}(?:付费|订阅|计划|方案)|需要付费计划"
        r"|model.{0,40}(?:not (?:yet )?unlocked|is locked|requires? (?:a )?(?:paid|pro|ultra))"
        r"|(?:haven't|hasn't|have not|has not) unlocked.{0,24}model"
        r"|(?:upgrade|subscribe).{0,60}(?:paid plan|subscription|unlock|access this model)"
        r"|(?:paid plan|paid subscription) (?:is )?required|unlock (?:this|the) model",
        message,
    ))


def classify_error(
    status: int, body: str, content_type: str = ""
) -> AistudioError | TransportError:
    if is_region_restricted_payload(body):
        return AccountRestrictedError("unsupportedRegion: current upstream region is unavailable")
    if is_account_verification_required_payload(body):
        return AccountVerificationRequiredError(body[:500])
    if is_login_redirect_payload(body):
        return SessionExpiredError("登录态已失效: 被重定向至 Google 登录页")
    grpc_code, msg = parse_upstream_grpc_error(body)
    clean_msg = msg or body[:200]
    if grpc_code == 8 or status == 429:
        return UsageLimitExceeded(f"配额耗尽: {clean_msg}", quota_detail=body)
    if grpc_code == 16 or status == 401 or re.search(
        r"""(?i)["'](?:reason|type)["']\s*:\s*["']authentication["']""", body
    ):
        return SessionExpiredError(f"认证失效 (HTTP 401): {clean_msg}")
    if is_model_unlocked_error_payload(msg) or is_model_unlocked_error_payload(body):
        return ModelLockedError(f"Model not unlocked (HTTP 403): {clean_msg}")
    if grpc_code == 7 or status == 403:
        if is_account_restricted_payload(clean_msg) or is_account_restricted_payload(
            body
        ):
            return AccountRestrictedError(f"账号服务受限 (HTTP 403): {clean_msg}")
        return AuthError(f"权限被拒绝 (HTTP 403): {clean_msg}")
    if status == 503:
        return RequestError(503, clean_msg)
    if is_html_payload(body, content_type):
        return TransportError(f"上游返回 HTML 错误页 (HTTP {status})")
    effective_status = GRPC_CODE_TO_HTTP.get(grpc_code, status) if grpc_code else status
    return RequestError(effective_status, clean_msg)


def is_transient_rpc_error(exc: Exception) -> bool:
    """识别 Google 上游偶发且完全随机的 RPC 路由 404 (Ambiguous request for service)。"""
    if isinstance(exc, RequestError) and exc.status == 404:
        err = str(exc).lower()
        return "ambiguous request for service" in err and "generatecontent" in err
    return False


def is_transport_error(exc: Exception) -> bool:
    """识别由于传输中断、签名超时或连接异常引起的网关传输故障。"""
    if isinstance(exc, TransportError):
        return True
    if isinstance(exc, (RuntimeError, TimeoutError)):
        err = str(exc).lower()
        return any(
            k in err
            for k in (
                "timeout",
                "closed",
                "aborted",
                "snapshot",
                "connection",
            )
        )
    return False
