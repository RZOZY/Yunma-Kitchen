"""解析 Google 账号 Cookie（支持 JSON 数组、Netscape 格式与 Header KV），并提供多账号探活。"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

from aistudio_api.infrastructure.utils.common import mask_email
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("cookie_parser")

DEFAULT_API_KEY = "AIzaSyDdP816MREB3SkjZO04QXbjsigfcI0GWOs"
DEFAULT_EXT_BIN = "CAASAUIwATgEQABQBFgDYgJKUHAAeAGQAQCYAQE="
DEFAULT_ORIGIN = "https://aistudio.google.com"
DEFAULT_USER_AGENT = "grpc-web-javascript/0.1"
DEFAULT_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:152.0) Gecko/20100101 Firefox/152.0"
)

BENEFIT_TIER_TO_NAME: dict[int, str] = {
    0: "Free",
    1: "Pro",
    2: "Ultra",
    3: "Plus",
}

BENEFIT_TIER_TO_HEADER: dict[str, str] = {
    "Plus": "TIER0",
    "Pro": "TIER1",
    "Ultra": "TIER2",
    "Ultra_20X": "TIER2",
}

_CANONICAL_TIERS: dict[str, str] = {
    "free": "Free",
    "plus": "Plus",
    "pro": "Pro",
    "ultra": "Ultra",
    "ultra_20x": "Ultra_20X",
}


def normalize_benefit_tier(tier: str | None) -> str:
    """Normalize benefit tier string into canonical name (Free / Plus / Pro / Ultra / Ultra_20X)."""
    if not tier:
        return "Free"
    return _CANONICAL_TIERS.get(tier.strip().lower(), "Free")


def parse_benefit_tier_response(raw_data: object) -> str:
    """解析 GetAiStudioBenefitTier 响应数组为标准权益名称 (Free / Pro / Ultra / Plus)。"""
    if isinstance(raw_data, str):
        text = raw_data.strip().removeprefix(")]}'").strip()
        if text.startswith("[,"):
            text = "[null," + text[2:]
        try:
            raw_data = json.loads(text)
        except Exception:
            return "Free"
    if not isinstance(raw_data, list) or not raw_data or raw_data[0] is None:
        return "Free"
    val = raw_data[0]
    if isinstance(val, bool):
        return "Free"
    if isinstance(val, (int, float)):
        return BENEFIT_TIER_TO_NAME.get(int(val), "Free")
    return "Free"


def get_tier_header_value(tier: str | None) -> str | None:
    """根据账号权益等级返回对应的 X-AIStudio-G1-Tier 请求头取值。"""
    if not tier:
        return None
    clean = normalize_benefit_tier(tier)
    return BENEFIT_TIER_TO_HEADER.get(clean)


# 外部导入时过滤的遥测与广告追踪 Cookie（保留 OSID / __Secure-OSID 供 aistudio.google.com 页面与 WAA 签名使用，RPC 请求通过 filter_minimal_cookies 严格按域隔离）。
DISCARDABLE_IMPORT_COOKIE_NAMES: frozenset[str] = frozenset(
    {
        "_ga",
        "_gid",
        "_gat",
        "_gcl_au",
        "1P_JAR",
        "DV",
        "AEC",
        "NID",
    }
)

AISTUDIO_HOST_ONLY_COOKIES: frozenset[str] = frozenset(
    {
        "OSID",
        "__Secure-OSID",
    }
)

ACCOUNT_HOST_ONLY_COOKIES: frozenset[str] = frozenset(
    {
        "LSID",
        "__Host-1PLSID",
        "__Host-3PLSID",
        "__Host-GAPS",
        "ACCOUNT_CHOOSER",
    }
)

_ALLOWED_HOST_COOKIES: frozenset[str] = frozenset(
    {
        "__Host-1PLSID",
        "__Host-3PLSID",
    }
)

MINIMAL_COOKIE_WHITELIST: frozenset[str] = frozenset(
    {
        "SID",
        "HSID",
        "SSID",
        "APISID",
        "SAPISID",
        "1PAPISID",
        "3PAPISID",
        "__Secure-1PSID",
        "__Secure-3PSID",
        "__Secure-1PAPISID",
        "__Secure-3PAPISID",
        "__Secure-1PSIDTS",
        "__Secure-3PSIDTS",
        "SIDCC",
        "__Secure-1PSIDCC",
        "__Secure-3PSIDCC",
    }
)

ROTATE_COOKIE_WHITELIST: frozenset[str] = (
    MINIMAL_COOKIE_WHITELIST | ACCOUNT_HOST_ONLY_COOKIES
)

ROTATING_SESSION_COOKIE_NAMES: tuple[str, ...] = (
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
    "SIDCC",
    "__Secure-1PSIDCC",
    "__Secure-3PSIDCC",
)


def filter_minimal_cookies(
    cookies: dict[str, str], *, include_account_host: bool = False
) -> dict[str, str]:
    """过滤保留核心鉴权 Cookie；默认排除 accounts.google.com 专属 Cookie。"""
    allowed = (
        ROTATE_COOKIE_WHITELIST if include_account_host else MINIMAL_COOKIE_WHITELIST
    )
    return {k: v for k, v in cookies.items() if k in allowed and v}


def compute_session_anchor(cookies: dict[str, str]) -> str:
    """提取浏览器会话锚点（用于识别同一窗口下的多登子账号 u/0..u/N）。"""
    if not cookies:
        return ""
    return (
        cookies.get("SAPISID")
        or cookies.get("__Secure-3PAPISID")
        or cookies.get("3PAPISID")
        or cookies.get("__Secure-1PAPISID")
        or cookies.get("1PAPISID")
        or cookies.get("SID")
        or cookies.get("__Secure-3PSID")
        or ""
    )


CORE_AUTH_COOKIES = frozenset({
    "SAPISID", "1PAPISID", "__Secure-1PAPISID", "3PAPISID", "__Secure-3PAPISID",
    "SID", "HSID", "SSID", "APISID", "__Secure-1PSID", "__Secure-3PSID",
    "OSID", "__Secure-OSID",
})


def valid_cookie_update(name: str, value: object) -> bool:
    if name not in CORE_AUTH_COOKIES:
        return True
    return (
        isinstance(value, str)
        and value.strip('"').lower() not in {"", "deleted", "null", "none", "undefined", "expired"}
        and not re.search(r"[\s\x00-\x1f\x7f-\x9f;]", value)
    )


def _expired_cookie(attrs: list[str]) -> bool:
    for attr in attrs:
        key, _, value = attr.partition("=")
        key = key.strip().lower()
        value = value.strip().strip('"')
        try:
            if key == "max-age" and int(value) <= 0:
                return True
            if key == "expires":
                dt = parsedate_to_datetime(value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt.timestamp() <= time.time():
                    return True
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    return False


def apply_set_cookies(
    cookies: dict[str, str],
    set_cookie_headers: list[str] | tuple[str, ...],
) -> list[str]:
    """将 HTTP 响应 Set-Cookie 头合并至 cookies 字典，返回发生变更的 Cookie 名称列表。"""
    updated: list[str] = []
    if not set_cookie_headers:
        return updated
    for raw in set_cookie_headers:
        if not raw or not isinstance(raw, str):
            continue
        parts = raw.split(";")
        if not parts or not parts[0]:
            continue
        nv, attrs = parts[0], parts[1:]
        eq = nv.find("=")
        if eq <= 0:
            continue
        name = nv[:eq].strip()
        if not valid_cookie_update(name, nv[eq + 1 :]):
            continue
        val = nv[eq + 1 :].strip()
        if not name or not val or val == "deleted":
            continue
        if name not in ROTATE_COOKIE_WHITELIST and name not in CORE_AUTH_COOKIES:
            continue
        attr_str = "; ".join(attrs)
        if re.search(r"domain=[^;]*gstatic\.com", attr_str, re.IGNORECASE):
            continue
        if _expired_cookie(attrs):
            continue
        if cookies.get(name) != val:
            cookies[name] = val
            updated.append(name)
    return updated


def parse_raw_cookies(raw: object) -> dict[str, str]:
    """万能 Cookie 解析器，支持：
    1. JSON 数组（EditThisCookie / Cookie-Editor 导出：`[{"name": "...", "value": "..."}, ...]`）
    2. JSON 对象（`{"cookies": [...]}` 或 `{"cookies": {"k": "v"}}`）
    3. Netscape / curl 格式（7 列 Tab 分隔）
    4. HTTP 请求头格式（`Cookie: k1=v1; k2=v2` 或带换行的多行键值对）
    """
    parsed: dict[str, str] = {}
    if not raw:
        return parsed

    text = raw.strip() if isinstance(raw, str) else json.dumps(raw)

    if re.match(r"^cookie:\s*", text, re.IGNORECASE):
        text = re.sub(r"^cookie:\s*", "", text, flags=re.IGNORECASE)

    # 1. 尝试 JSON 格式
    if text.startswith(("{", "[")):
        try:
            obj = json.loads(text)
            if isinstance(obj, list):
                for item in obj:
                    if (
                        isinstance(item, dict)
                        and item.get("name")
                        and item.get("value") is not None
                    ):
                        k = str(item["name"]).strip()
                        v = str(item["value"]).strip()
                        if k and v:
                            parsed[k] = v
                if parsed:
                    return parsed
            elif isinstance(obj, dict):
                if isinstance(obj.get("cookie"), str):
                    text = obj["cookie"]
                elif isinstance(obj.get("cookies"), str):
                    text = obj["cookies"]
                elif isinstance(obj.get("cookies"), list):
                    for item in obj["cookies"]:
                        if (
                            isinstance(item, dict)
                            and item.get("name")
                            and item.get("value") is not None
                        ):
                            k = str(item["name"]).strip()
                            v = str(item["value"]).strip()
                            if k and v:
                                parsed[k] = v
                    if parsed:
                        return parsed
                elif isinstance(obj.get("cookies"), dict):
                    for k, v in obj["cookies"].items():
                        if k and v is not None:
                            parsed[str(k).strip()] = str(v).strip()
                    return parsed
                else:
                    for k, v in obj.items():
                        if isinstance(v, str) and k and v.strip():
                            parsed[str(k).strip()] = v.strip()
                    if parsed:
                        return parsed
        except Exception:
            pass

    # 2. 按行与分号拆分解析
    lines = re.split(r"[\r\n;]+", text)
    ignored_keys = {
        "domain",
        "path",
        "expires",
        "samesite",
        "secure",
        "httponly",
        "priority",
        "hostonly",
    }

    for line in lines:
        trimmed = line.strip()
        if trimmed.startswith("#HttpOnly_"):
            trimmed = trimmed[len("#HttpOnly_"):].strip()
        if not trimmed or trimmed.startswith("#"):
            continue

        # Netscape 7 列 Tab 分隔
        if "\t" in trimmed:
            cols = trimmed.split("\t")
            if len(cols) >= 7:
                k = cols[5].strip() if len(cols) > 5 else ""
                v = cols[6].strip() if len(cols) > 6 else ""
                if k and v and k.lower() not in ignored_keys:
                    parsed[k] = v
                continue

        # 标准 KV：name=value
        if "=" in trimmed:
            k, _, v = trimmed.partition("=")
            k = k.strip()
            v = v.strip()
            k = re.sub(r"^cookie:\s*", "", k, flags=re.IGNORECASE)
            if (v.startswith('"') and v.endswith('"')) or (
                v.startswith("'") and v.endswith("'")
            ):
                v = v[1:-1]
            if k and v and k.lower() not in ignored_keys:
                parsed[k] = v

    return parsed


def calculate_sapisid_hash(
    cookies: dict[str, str], origin: str = DEFAULT_ORIGIN
) -> str:
    """计算 Google SAPISIDHASH 鉴权头部。"""
    sapisid = (
        cookies.get("SAPISID")
        or cookies.get("__Secure-3PAPISID")
        or cookies.get("3PAPISID")
        or cookies.get("__Secure-1PAPISID")
        or cookies.get("1PAPISID")
        or cookies.get("APISID")
        or ""
    )
    if not sapisid:
        return ""

    ts = int(time.time())

    def calc_hash(val: str) -> str:
        return hashlib.sha1(f"{ts} {val} {origin}".encode()).hexdigest()

    parts = [f"SAPISIDHASH {ts}_{calc_hash(sapisid)}"]
    one = cookies.get("__Secure-1PAPISID") or cookies.get("1PAPISID") or sapisid
    parts.append(f"SAPISID1PHASH {ts}_{calc_hash(one)}")
    three = cookies.get("__Secure-3PAPISID") or cookies.get("3PAPISID") or sapisid
    parts.append(f"SAPISID3PHASH {ts}_{calc_hash(three)}")
    return " ".join(parts)


def parse_wiz_global_data(html_text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for match in re.finditer(r"""["'](WIu0Nc|oPEP7c|QrtxK)["']\s*:\s*""", html_text):
        try:
            value, _ = json.JSONDecoder().raw_decode(html_text, match.end())
        except ValueError:
            continue
        if isinstance(value, (str, int)):
            result[match[1]] = str(value)
    return result


def encode_logging_context_bin(raw_json: object) -> str:
    """Encode positional protobuf JSON fields using their 1-based field numbers."""
    def varint(n: int) -> bytes:
        n &= (1 << 64) - 1
        out = bytearray()
        while n >= 128:
            out.append((n & 127) | 128)
            n >>= 7
        out.append(n)
        return bytes(out)

    def encode(fields: list[object]) -> bytes:
        out = bytearray()
        for index, value in enumerate(fields, 1):
            if isinstance(value, bool):
                out.extend(varint(index << 3) + varint(1 if value else 0))
            elif isinstance(value, int):
                out.extend(varint(index << 3) + varint(value))
            elif isinstance(value, (str, list)):
                data = encode(value) if isinstance(value, list) else value.encode()
                out.extend(varint((index << 3) | 2) + varint(len(data)) + data)
        return bytes(out)

    if not isinstance(raw_json, list):
        return ""
    if len(raw_json) == 1 and isinstance(raw_json[0], list):
        raw_json = raw_json[0]
    return base64.b64encode(encode(raw_json)).decode("ascii")


def build_makersuite_headers(
    cookies: dict[str, str] | None = None,
    *,
    auth_user: str = "0",
    tier: str | None = None,
    include_visit_id: bool = False,
) -> dict[str, str]:
    """Build standard Google AI Studio MakerSuiteService RPC headers aligned with Firefox 152 XHR profile."""
    accept_lang = "en-US,en;q=0.9"
    try:
        from aistudio_api.infrastructure.waa.daemon import resolve_proxy_geo_profile

        _, _, accept_lang = resolve_proxy_geo_profile()
    except Exception:
        pass
    headers: dict[str, str] = {
        "Accept": "*/*",
        "Accept-Language": accept_lang,
        "Content-Type": "application/json+protobuf",
        "X-User-Agent": DEFAULT_USER_AGENT,
        "X-Goog-Api-Key": DEFAULT_API_KEY,
        "X-Goog-AuthUser": str(auth_user or "0"),
        "X-Goog-Ext-519733851-bin": DEFAULT_EXT_BIN,
        "Origin": DEFAULT_ORIGIN,
        "Referer": f"{DEFAULT_ORIGIN}/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
        "TE": "trailers",
        "User-Agent": DEFAULT_BROWSER_USER_AGENT,
    }
    if include_visit_id:
        headers["X-AIStudio-Visit-Id"] = f"v1_{uuid.uuid4()}"
    tier_header = get_tier_header_value(tier)
    if tier_header:
        headers["X-AIStudio-G1-Tier"] = tier_header
    if cookies:
        auth_header = calculate_sapisid_hash(cookies)
        if auth_header:
            headers["Authorization"] = auth_header
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items() if v)
    return headers


def canonical_cookie_domain(name: str, raw_domain: str | None = None) -> str:
    """Resolve safe Google domain scope for a cookie (preventing OSID / LSID cross-subdomain leakage)."""
    dom = (raw_domain or "").strip().lower()
    if name in AISTUDIO_HOST_ONLY_COOKIES:
        if dom and (dom == "aistudio.google.com" or dom.endswith(".aistudio.google.com")):
            return dom.lstrip(".")
        return "aistudio.google.com"
    if name in ACCOUNT_HOST_ONLY_COOKIES or name.startswith("__Host-"):
        if dom and (dom == "accounts.google.com" or dom.endswith(".accounts.google.com")):
            return dom.lstrip(".")
        return "accounts.google.com"
    if dom and (dom == "google.com" or dom == ".google.com" or dom.endswith(".google.com")):
        return ".google.com" if dom == "google.com" else dom
    return ".google.com"


def _is_discarded_cookie_name(name: str, *, discard_transient: bool = True) -> bool:
    if not name:
        return True
    if name.startswith("__Host-") and name not in _ALLOWED_HOST_COOKIES:
        return True
    if discard_transient and (
        name in DISCARDABLE_IMPORT_COOKIE_NAMES
        or name.startswith(("_ga_", "_gcl_"))
    ):
        return True
    return False


def parse_cookie_string(
    raw: object, *, discard_transient: bool = True
) -> dict[str, object]:
    """将任意格式 Cookie 解析为持久化结构 `{"cookies": [...]}`，保留 OSID / LSID 域名隔离元数据。"""
    if not raw:
        return {"cookies": []}

    text = raw.strip() if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    if re.match(r"^cookie:\s*", text, re.IGNORECASE):
        text = re.sub(r"^cookie:\s*", "", text, flags=re.IGNORECASE)

    structured_items: list[dict[str, object]] | None = None
    if text.startswith(("{", "[")):
        try:
            obj = json.loads(text)
            cand_list = obj if isinstance(obj, list) else (obj.get("cookies") if isinstance(obj, dict) and isinstance(obj.get("cookies"), list) else None)
            if isinstance(cand_list, list):
                structured_items = [x for x in cand_list if isinstance(x, dict)]
        except Exception:
            structured_items = None

    if structured_items is not None:
        dedup: dict[tuple[str, str, str], dict[str, object]] = {}
        for item in structured_items:
            name = str(item.get("name") or "").strip()
            val_raw = item.get("value")
            value = str(val_raw).strip() if val_raw is not None else ""
            if not name or not value or _is_discarded_cookie_name(name, discard_transient=discard_transient):
                continue
            raw_dom = str(item.get("domain") or "").strip()
            dom = canonical_cookie_domain(name, raw_dom)
            path = str(item.get("path") or "/").strip() or "/"
            rec: dict[str, object] = {"name": name, "value": value}
            has_rich = any(k in item for k in ("domain", "path", "httpOnly", "secure", "expirationDate", "expires", "sameSite"))
            if has_rich or dom != ".google.com":
                rec["domain"] = dom
                rec["path"] = path
                exp_v = item.get("expirationDate", item.get("expires"))
                if isinstance(exp_v, (int, float)) and not isinstance(exp_v, bool) and exp_v > 0:
                    rec["expirationDate"] = float(exp_v)
                if isinstance(item.get("httpOnly"), bool):
                    rec["httpOnly"] = item["httpOnly"]
                if isinstance(item.get("secure"), bool):
                    rec["secure"] = item["secure"]
                if isinstance(item.get("sameSite"), str) and item["sameSite"].strip():
                    rec["sameSite"] = item["sameSite"].strip()
                if isinstance(item.get("session"), bool):
                    rec["session"] = item["session"]
            dedup[(dom, path, name)] = rec
        if dedup:
            return {"cookies": list(dedup.values())}

    cookie_dict = parse_raw_cookies(raw)
    cookies: list[dict[str, object]] = []
    for name, value in cookie_dict.items():
        if _is_discarded_cookie_name(name, discard_transient=discard_transient):
            continue
        dom = canonical_cookie_domain(name)
        rec_kv: dict[str, object] = {"name": name, "value": value}
        if dom != ".google.com":
            rec_kv["domain"] = dom
            rec_kv["path"] = "/"
        cookies.append(rec_kv)
    return {"cookies": cookies}


def merge_cookie_records(
    auth_file: str | Path | None,
    updated_cookies: dict[str, str],
) -> dict[str, object]:
    """合并更新 Cookie 值，同时完整保留原有 auth.json 中的 OSID 与 domain/httpOnly/expirationDate 元数据。"""
    updated_cookies = {
        k: v for k, v in updated_cookies.items() if valid_cookie_update(k, v)
    }
    existing_list: list[dict[str, object]] = []
    if auth_file:
        p = Path(auth_file)
        if p.is_file():
            try:
                raw_data = json.loads(p.read_text(encoding="utf-8"))
                raw_c = raw_data.get("cookies") if isinstance(raw_data, dict) else None
                if isinstance(raw_c, list):
                    existing_list = [dict(c) for c in raw_c if isinstance(c, dict) and c.get("name")]
            except Exception:
                existing_list = []

    seen_names: set[str] = set()
    out_records: list[dict[str, object]] = []
    for rec in existing_list:
        name = str(rec.get("name") or "").strip()
        if not name or _is_discarded_cookie_name(name, discard_transient=True):
            continue
        new_val = updated_cookies.get(name)
        val = str(new_val).strip() if new_val else str(rec.get("value") or "").strip()
        if not val:
            continue
        updated_rec = dict(rec)
        updated_rec["name"] = name
        updated_rec["value"] = val
        dom = canonical_cookie_domain(name, str(rec.get("domain") or ""))
        if "domain" in updated_rec or dom != ".google.com":
            updated_rec["domain"] = dom
            updated_rec.setdefault("path", "/")
        out_records.append(updated_rec)
        seen_names.add(name)

    for name, val_raw in updated_cookies.items():
        val = str(val_raw or "").strip()
        if not name or not val or name in seen_names or _is_discarded_cookie_name(name, discard_transient=True):
            continue
        dom = canonical_cookie_domain(name)
        new_rec: dict[str, object] = {"name": name, "value": val}
        if dom != ".google.com":
            new_rec["domain"] = dom
            new_rec["path"] = "/"
        out_records.append(new_rec)
        seen_names.add(name)

    return {"cookies": out_records}


def build_signer_cookie_payload(
    cookies: dict[str, str],
    auth_file: str | Path | None = None,
) -> str:
    """构建传给 Go waa-signer 的凭据载荷：存在域名元数据或 OSID/LSID 时传递完整按域 JSON，纯最小集时保持简洁头部兼容。"""
    allowed_signer_names = MINIMAL_COOKIE_WHITELIST | AISTUDIO_HOST_ONLY_COOKIES | _ALLOWED_HOST_COOKIES | {"LSID"}
    has_rich_file = False
    records: list[dict[str, object]] = []
    if auth_file:
        p = Path(auth_file)
        if p.is_file():
            merged_state = merge_cookie_records(p, cookies or {})
            raw_recs = merged_state.get("cookies")
            if isinstance(raw_recs, list) and raw_recs:
                for r in raw_recs:
                    if not isinstance(r, dict):
                        continue
                    nm = str(r.get("name") or "").strip()
                    vl = str(r.get("value") or "").strip()
                    if nm in allowed_signer_names and vl:
                        rec_copy = dict(r)
                        rec_copy["domain"] = canonical_cookie_domain(nm, str(r.get("domain") or ""))
                        rec_copy.setdefault("path", "/")
                        records.append(rec_copy)
                        has_rich_file = True

    if not records and cookies:
        has_host_scoped = any(k in (AISTUDIO_HOST_ONLY_COOKIES | _ALLOWED_HOST_COOKIES | {"LSID"}) and v for k, v in cookies.items())
        if not has_host_scoped:
            min_c = filter_minimal_cookies(cookies)
            return "; ".join(f"{k}={v}" for k, v in min_c.items())
        for nm, vl in cookies.items():
            if nm in allowed_signer_names and vl:
                records.append(
                    {
                        "name": nm,
                        "value": str(vl),
                        "domain": canonical_cookie_domain(nm),
                        "path": "/",
                    }
                )
                has_rich_file = True

    if has_rich_file and records:
        return json.dumps({"cookies": records}, ensure_ascii=False)
    min_c = filter_minimal_cookies(cookies or {})
    return "; ".join(f"{k}={v}" for k, v in min_c.items())


def get_auth_user_from_meta(auth_file: str | Path | None) -> str:
    """Read auth_user index from meta.json adjacent to auth_file."""
    if auth_file:
        try:
            meta_path = Path(auth_file).parent / "meta.json"
            if meta_path.is_file():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                return str(meta.get("auth_user") or "0")
        except Exception:
            pass
    return "0"


def get_cookie_id_from_meta(auth_file: str | Path | None) -> str:
    """读取导入代际；旧版元数据缺少 cookie_id 时使用空串。"""
    if auth_file:
        try:
            meta_path = Path(auth_file).parent / "meta.json"
            if meta_path.is_file():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                return str(meta.get("cookie_id") or "")
        except Exception:
            pass
    return ""


def get_tier_from_meta(auth_file: str | Path | None) -> str:
    """Read benefit tier from meta.json adjacent to auth_file."""
    if auth_file:
        try:
            meta_path = Path(auth_file).parent / "meta.json"
            if meta_path.is_file():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                return normalize_benefit_tier(str(meta.get("tier") or "Free"))
        except Exception:
            pass
    return "Free"


def load_cookies_from_auth_file(auth_file: str | Path | None) -> dict[str, str]:
    """Read cookies from auth_file into a name-value dictionary."""
    if not auth_file:
        return {}
    path = Path(auth_file)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cookies = data.get("cookies") or []
        if isinstance(cookies, list):
            return {
                str(c.get("name") or ""): str(c.get("value") or "")
                for c in cookies
                if isinstance(c, dict) and c.get("name")
            }
        if isinstance(cookies, dict):
            return {str(k): str(v) for k, v in cookies.items() if k}
    except Exception as e:
        logger.warning("读取 Cookie 文件失败 (%s): %s", auth_file, e)
    return {}


def parse_emails_from_ogs_html(
    html_text: str, default_auth_user: str = "0"
) -> dict[str, str]:
    """从 Google OGS Widget 或 AI Studio HTML 中提取 u/{index} 对应的真实邮箱字典。"""
    mapping: dict[str, str] = {}
    if not html_text:
        return mapping
    m_primary = re.search(r'"oPEP7c"\s*:\s*"([^"@\s]+@[^"\s]+)"', html_text)
    if m_primary:
        mapping[str(default_auth_user)] = m_primary.group(1).strip().lower()
    for m in re.finditer(
        r'data-au="(\d+)"\s+data-email="([^"@\s]+@[^"\s]+)"', html_text
    ):
        mapping[m.group(1)] = m.group(2).strip().lower()
    for m in re.finditer(
        r'data-email="([^"@\s]+@[^"\s]+)"\s+data-au="(\d+)"', html_text
    ):
        mapping[m.group(2)] = m.group(1).strip().lower()
    return mapping


async def probe_account_emails_map(
    raw_or_dict: object,
    auth_user: str = "0",
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, str]:
    """通过 Google OneGoogleWidget / AI Studio 页面探测全部已登录子账号的邮箱映射。"""
    cookie_dict = (
        raw_or_dict
        if isinstance(raw_or_dict, dict)
        and all(isinstance(v, str) for v in raw_or_dict.values())
        else parse_raw_cookies(raw_or_dict)
    )
    if not cookie_dict:
        return {}

    import httpx

    from aistudio_api.config import settings

    u_index = str(auth_user or "0")
    cookie_header = "; ".join(f"{k}={v}" for k, v in cookie_dict.items())
    headers = {
        "User-Agent": DEFAULT_BROWSER_USER_AGENT,
        "Cookie": cookie_header,
    }

    async def _do_fetch(http_client: httpx.AsyncClient) -> dict[str, str]:
        resp = await http_client.get(
            f"https://ogs.google.com/u/{u_index}/widget/account",
            headers=headers,
        )
        if resp.status_code == 200:
            emails = parse_emails_from_ogs_html(resp.text, u_index)
            if emails:
                return emails
        resp_ai = await http_client.get(
            f"https://aistudio.google.com/u/{u_index}/prompts/new_chat",
            headers=headers,
        )
        if resp_ai.status_code == 200:
            return parse_emails_from_ogs_html(resp_ai.text, u_index)
        return {}

    try:
        if client is not None:
            return await _do_fetch(client)
        async with httpx.AsyncClient(
            timeout=8.0,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
            follow_redirects=True,
        ) as new_client:
            return await _do_fetch(new_client)
    except Exception as e:
        logger.debug("探测子账号 u/%s 邮箱失败: %s", u_index, e)
    return {}


async def probe_account_email(
    raw_or_dict: object,
    auth_user: str = "0",
    *,
    client: httpx.AsyncClient | None = None,
) -> str | None:
    """探测单个指定 auth_user 的登录邮箱。"""
    u_index = str(auth_user or "0")
    emails_map = await probe_account_emails_map(
        raw_or_dict, auth_user=u_index, client=client
    )
    if u_index in emails_map:
        return emails_map[u_index]
    if u_index != "0":
        root_map = await probe_account_emails_map(
            raw_or_dict, auth_user="0", client=client
        )
        if u_index in root_map:
            return root_map[u_index]
    return None


async def probe_account_benefit_tier(
    raw_or_dict: object,
    auth_user: str = "0",
    *,
    client: httpx.AsyncClient | None = None,
    default: str | None = "Free",
) -> str | None:
    """通过 GetAiStudioBenefitTier RPC 探测指定子账号的订阅权益等级。"""
    cookie_dict = (
        raw_or_dict
        if isinstance(raw_or_dict, dict)
        and all(isinstance(v, str) for v in raw_or_dict.values())
        else parse_raw_cookies(raw_or_dict)
    )
    if not cookie_dict:
        return default

    import httpx

    from aistudio_api.config import settings

    u_index = str(auth_user or "0")
    headers = build_makersuite_headers(
        filter_minimal_cookies(cookie_dict),
        auth_user=u_index,
        include_visit_id=True,
    )
    tier_url = "https://alkalimakersuite-pa.clients6.google.com/$rpc/google.internal.alkali.applications.makersuite.v1.MakerSuiteService/GetAiStudioBenefitTier"
    try:
        if client is not None:
            resp = await client.post(tier_url, headers=headers, content="[]")
            if resp.status_code == 200:
                return parse_benefit_tier_response(resp.text)
            logger.debug(
                "探测子账号 u/%s 权益等级返回 HTTP %d", u_index, resp.status_code
            )
            return default
        async with httpx.AsyncClient(
            timeout=8.0,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
        ) as new_cli:
            resp = await new_cli.post(tier_url, headers=headers, content="[]")
            if resp.status_code == 200:
                return parse_benefit_tier_response(resp.text)
            logger.debug(
                "探测子账号 u/%s 权益等级返回 HTTP %d", u_index, resp.status_code
            )
    except Exception as e:
        logger.debug("探测子账号 u/%s 权益等级失败: %s", u_index, e)
    return default


async def probe_aistudio_session(
    raw_or_dict: object,
    *,
    client: httpx.AsyncClient | None = None,
    user_agent: str | None = None,
) -> tuple[bool, str]:
    """探测 AI Studio 登录会话是否仍然存活。

    访问 https://aistudio.google.com/（不跟随重定向）：
    - 200 OK：会话存活 -> (True, "ok")
    - 302 跳转至 /welcome 或 ServiceLogin：会话已登出/失效 -> (False, "signed_out")
    - 其他状态或网络抖动：默认视为存活，避免误杀有效凭据。
    """
    cookie_dict = (
        raw_or_dict
        if isinstance(raw_or_dict, dict)
        and all(isinstance(v, str) for v in raw_or_dict.values())
        else parse_raw_cookies(raw_or_dict)
    )
    min_cookies = filter_minimal_cookies(cookie_dict)
    if not min_cookies:
        return False, "no_cookies"

    import httpx

    from aistudio_api.config import settings

    cookie_header = "; ".join(f"{k}={v}" for k, v in min_cookies.items())
    headers = {
        "Cookie": cookie_header,
        "User-Agent": user_agent or DEFAULT_BROWSER_USER_AGENT,
    }

    async def _do_probe(http_client: httpx.AsyncClient) -> tuple[bool, str]:
        resp = await http_client.get(
            "https://aistudio.google.com/",
            headers=headers,
            follow_redirects=False,
        )
        if 300 <= resp.status_code < 400:
            loc = resp.headers.get("location") or ""
            if re.search(
                r"/welcome\b|ServiceLogin|accounts\.google\.com", loc, re.IGNORECASE
            ):
                return False, "signed_out"
            return True, "redirect"
        if resp.status_code == 200:
            return True, "ok"
        return True, f"http_{resp.status_code}"

    try:
        if client is not None:
            return await _do_probe(client)
        async with httpx.AsyncClient(
            timeout=10.0,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
            follow_redirects=False,
        ) as new_client:
            return await _do_probe(new_client)
    except Exception as e:
        return True, f"probe_error:{e}"


async def verify_makersuite_auth(
    raw_or_dict: object,
    auth_user: str = "0",
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, int, str]:
    """通过带 SAPISIDHASH 的 MakerSuiteService RPC 权威验证账号鉴权是否仍然有效。

    仅当 Google 明确返回 HTTP 401（或 403 且包含 UNAUTHENTICATED / LOGIN_REQUIRED）时才判定失效；
    被动网页 302、429 限流、5xx 或网络抖动均视为存活/不确定，绝不误判账号失效。
    """
    cookie_dict = (
        raw_or_dict
        if isinstance(raw_or_dict, dict)
        and all(isinstance(v, str) for v in raw_or_dict.values())
        else parse_raw_cookies(raw_or_dict)
    )
    min_cookies = filter_minimal_cookies(cookie_dict)
    if not min_cookies or not calculate_sapisid_hash(min_cookies):
        return False, 0, "missing_sapisid"

    import httpx

    from aistudio_api.config import settings

    u_index = str(auth_user or "0")
    headers = build_makersuite_headers(
        min_cookies,
        auth_user=u_index,
        include_visit_id=True,
    )
    tier_url = "https://alkalimakersuite-pa.clients6.google.com/$rpc/google.internal.alkali.applications.makersuite.v1.MakerSuiteService/GetAiStudioBenefitTier"

    async def _check(http_client: httpx.AsyncClient) -> tuple[bool, int, str]:
        resp = await http_client.post(tier_url, headers=headers, content="[]")
        code = resp.status_code
        if code == 401:
            return False, 401, "unauthenticated"
        if code == 403:
            body_up = (resp.text or "").upper()
            if "UNAUTHENTICATED" in body_up or "LOGIN_REQUIRED" in body_up:
                return False, 403, "unauthenticated"
        return True, code, "ok"

    try:
        if client is not None:
            return await _check(client)
        async with httpx.AsyncClient(
            timeout=10.0,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
        ) as new_cli:
            return await _check(new_cli)
    except Exception as e:
        return True, 0, f"network_inconclusive:{e}"


async def rotate_google_cookies(
    cookies: dict[str, str],
    *,
    client: httpx.AsyncClient | None = None,
    user_agent: str | None = None,
    timeout: float = 15.0,
) -> dict[str, object]:
    """调用 accounts.google.com/RotateCookies 刷新短效滚动凭据 (__Secure-1PSIDTS / SIDCC)。

    若调用成功，原地更新传入的 cookies 字典并返回 {"ok": True, "status": 200, "updated": [...]}。
    """
    if not cookies:
        return {"ok": False, "status": 0, "updated": []}

    has_rotation_seed = any(
        cookies.get(k)
        for k in (
            "LSID",
            "__Host-1PLSID",
            "__Host-3PLSID",
            "__Secure-1PSIDTS",
            "__Secure-3PSIDTS",
        )
    )
    if not has_rotation_seed:
        return {"ok": False, "status": 0, "updated": [], "skipped": "missing_seed"}

    import httpx

    from aistudio_api.config import settings

    rotate_cookies_map = filter_minimal_cookies(cookies, include_account_host=True)
    cookie_header = "; ".join(f"{k}={v}" for k, v in rotate_cookies_map.items())
    if not cookie_header:
        return {"ok": False, "status": 0, "updated": []}

    effective_ua = user_agent or DEFAULT_BROWSER_USER_AGENT
    accept_lang = "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7"
    try:
        from aistudio_api.infrastructure.waa.daemon import resolve_proxy_geo_profile

        _, _, accept_lang = resolve_proxy_geo_profile()
    except Exception:
        pass

    page_url = "https://accounts.google.com/RotateCookiesPage?origin=https://aistudio.google.com"

    async def _do_rotate(http_client: httpx.AsyncClient) -> dict[str, object]:
        updated: list[str] = []
        tok19 = ""
        try:
            page_resp = await http_client.get(
                page_url,
                headers={
                    "Cookie": cookie_header,
                    "User-Agent": effective_ua,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": accept_lang,
                    "Referer": "https://aistudio.google.com/",
                    "Sec-Fetch-Dest": "iframe",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Site": "same-site",
                },
            )
            page_sc = page_resp.headers.get_list("set-cookie")
            for k in apply_set_cookies(cookies, page_sc):
                if k not in updated:
                    updated.append(k)
            if page_resp.status_code == 200 and page_resp.text:
                m_tok = re.search(r"init\(\s*['\"]([^'\"]+)['\"]", page_resp.text)
                if m_tok:
                    tok19 = m_tok.group(1).strip()
        except Exception:
            tok19 = ""

        latest_map = filter_minimal_cookies(cookies, include_account_host=True)
        latest_cookie_hdr = "; ".join(f"{k}={v}" for k, v in latest_map.items()) or cookie_header
        if not tok19 or tok19 == str(-1_234_567_890):
            return {"ok": False, "status": 0, "updated": [], "skipped": "missing_dynamic_token"}
        body = json.dumps([None, tok19])
        headers = {
            "Cookie": latest_cookie_hdr,
            "User-Agent": effective_ua,
            "Accept": "*/*",
            "Accept-Language": accept_lang,
            "Content-Type": "application/json",
            "Origin": "https://accounts.google.com",
            "Referer": page_url,
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        }
        resp = await http_client.post(
            "https://accounts.google.com/RotateCookies",
            headers=headers,
            content=body,
        )
        set_cookies = resp.headers.get_list("set-cookie")
        for k in apply_set_cookies(cookies, set_cookies):
            if k not in updated:
                updated.append(k)
        return {
            "ok": resp.status_code == 200,
            "status": resp.status_code,
            "updated": updated,
            "has_dynamic_token": bool(tok19),
        }

    try:
        if client is not None:
            return await _do_rotate(client)
        async with httpx.AsyncClient(
            timeout=timeout,
            proxy=settings.proxy_url,
            trust_env=not bool(settings.proxy_url),
        ) as new_client:
            return await _do_rotate(new_client)
    except Exception as e:
        logger.debug("请求 RotateCookies 失败: %s", e)
        return {"ok": False, "status": 0, "updated": [], "error": str(e)}


async def probe_google_accounts_infinite(
    raw_or_dict: object,
    *,
    max_fails_in_a_row: int = 1,
) -> list[dict[str, object]]:
    """一路向下探测多账号登录索引（u/0, u/1, u/2...），直到探测失败为止。

    Returns:
        有效账号列表，例如 [{"auth_user": "0", "status_code": 200, "name": "Google Account (u/0)"}, ...]
    """
    cookie_dict = parse_raw_cookies(raw_or_dict)
    if not cookie_dict:
        return []

    import httpx

    from aistudio_api.config import settings

    valid_accounts: list[dict[str, object]] = []

    auth_user_idx = 0
    consecutive_failures = 0
    async with httpx.AsyncClient(
        timeout=10.0,
        proxy=settings.proxy_url,
        trust_env=not bool(settings.proxy_url),
    ) as client:
        emails_map = await probe_account_emails_map(
            cookie_dict, auth_user="0", client=client
        )
        while True:
            u_index = str(auth_user_idx)
            headers = build_makersuite_headers(
                cookie_dict,
                auth_user=u_index,
                include_visit_id=True,
            )
            url = "https://alkalimakersuite-pa.clients6.google.com/$rpc/google.internal.alkali.applications.makersuite.v1.MakerSuiteService/ListModels"
            try:
                resp = await client.post(url, headers=headers, content="[]")
                # 200 (OK), 400 (Bad Request on param but authed), 403 (Forbidden/Permission/Quota) 均表示此账号 Session 存在
                # 401 表示该 auth_user 未登录或 Session 无效
                if resp.status_code in (200, 400, 403):
                    consecutive_failures = 0
                    detected_tier = "Free"
                    tier_url = "https://alkalimakersuite-pa.clients6.google.com/$rpc/google.internal.alkali.applications.makersuite.v1.MakerSuiteService/GetAiStudioBenefitTier"
                    try:
                        tier_resp = await client.post(
                            tier_url, headers=headers, content="[]"
                        )
                        if tier_resp.status_code == 200:
                            detected_tier = parse_benefit_tier_response(tier_resp.text)
                    except Exception:
                        pass
                    detected_email = emails_map.get(u_index)
                    if not detected_email:
                        try:
                            extra_map = await probe_account_emails_map(
                                cookie_dict, auth_user=u_index, client=client
                            )
                            emails_map.update(extra_map)
                            detected_email = emails_map.get(u_index)
                        except Exception:
                            pass
                    valid_accounts.append(
                        {
                            "auth_user": u_index,
                            "status_code": resp.status_code,
                            "name": f"Google Account (u/{u_index})",
                            "email": detected_email,
                            "tier": detected_tier,
                        }
                    )
                    logger.info(
                        "探活子账号 u/%s 成功: 状态码=%d, 邮箱=%s, 等级=%s",
                        u_index,
                        resp.status_code,
                        mask_email(detected_email) if detected_email else "无",
                        detected_tier,
                    )
                elif resp.status_code == 401:
                    consecutive_failures += 1
                    logger.debug("子账号 u/%s 未授权 (HTTP 401)", u_index)
                else:
                    consecutive_failures += 1
                    logger.debug(
                        "子账号 u/%s 探活返回 HTTP %d", u_index, resp.status_code
                    )
            except Exception as e:
                consecutive_failures += 1
                logger.debug("子账号 u/%s 探活请求异常: %s", u_index, e)

            if consecutive_failures >= max_fails_in_a_row:
                break

            auth_user_idx += 1

    return valid_accounts
