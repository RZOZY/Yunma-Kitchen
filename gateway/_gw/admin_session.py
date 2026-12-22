from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import Response

from .facade import gw
from .edge_check import PUBLIC_HOSTS

__all__ = (
    '_is_literal_ip', '_is_admin_host', '_local_admin', '_is_admin_entry',
    '_is_portal_login_allowed', 'custom_login_page', 'portal_login_page', '_write_private_text',
    '_is_trusted_proxy_peer', '_client_ip', '_is_https_request', '_login_blocked',
    '_login_fail', '_login_success', '_resolve_login_role', '_admin_password',
    '_admin_portal_token', 'gateway_login', 'gateway_logout', 'SLUG_ADMIN_HTML',
    '_admin_secret', '_csrf_token_for', '_extract_cookie', '_issue_admin_cookie',
    '_parse_admin_cookie', '_admin_cookie_ok', 'slug_admin_page', 'slug_get', 'slug_set',
    '_resolve_cloudflared_exe', '_terminate_proc', '_stop_quick_tunnels',
    '_next_quick_log_file', '_start_quick_tunnel', '_wait_quick_url', '_finish_quick_cleanup',
    '_rotate_quick_tunnel', 'quick_url_get', 'quick_url_rotate', '_check_admin_csrf',
    '_require_admin_api', 'MY_QUOTA_HTML', '_rewrite_upstream_html', '_handle_upstream_console',
)


def _is_literal_ip(host: str) -> bool:
    clean = (host or "").strip().strip("[]")
    if not clean:
        return False
    try:
        gw().ipaddress.ip_address(clean)
        return True
    except ValueError:
        return False


def _is_admin_host(request: Request) -> bool:
    host = gw()._host_of(request)
    if host.rstrip(".") in PUBLIC_HOSTS:
        return False
    if host == "admin.yunmaomao.org":
        return True
    if gw().GATEWAY_ADMIN_HOST:
        return host == gw().GATEWAY_ADMIN_HOST
    return gw().DOMAIN_SUFFIX != ".example.com" and gw()._slug_of(host) == gw().ADMIN_SLUG


def _local_admin(request: Request) -> bool:
    return not gw()._is_public(request) and gw()._host_of(request) in {"127.0.0.1", "localhost", "::1"}


def _is_admin_entry(request: Request, *, check_cookie: bool = True) -> bool:
    host = gw()._host_of(request)
    if host.rstrip(".") in PUBLIC_HOSTS:
        return False
    if host == "admin.yunmaomao.org":
        return True
    if gw().GATEWAY_ADMIN_HOST:
        return gw()._is_admin_host(request) or gw()._local_admin(request)
    slug = gw()._slug_of(host)
    require_portal = gw().PUBLIC_REQUIRE_PORTAL and not gw()._local_admin(request)
    if host.endswith(".trycloudflare.com"):
        current = gw()._quick_host()
        if current and host != current:
            return False
        if gw().QUICK_ALLOW_ADMIN and not require_portal:
            return True
        return check_cookie and gw()._admin_cookie_ok(request)
    if slug and slug != gw().ADMIN_SLUG:
        return False
    if require_portal and not (gw().DOMAIN_SUFFIX != ".example.com" and slug == gw().ADMIN_SLUG):
        return check_cookie and not gw()._is_literal_ip(host) and gw()._admin_cookie_ok(request)
    if not gw()._is_public(request):
        if host in ("127.0.0.1", "localhost", "::1") or gw()._is_literal_ip(host):
            return True
        if host:
            return True
    if slug == gw().ADMIN_SLUG or host == gw().DOMAIN_SUFFIX.lstrip("."):
        return True
    # 未配置自定义多子域名规则（DOMAIN_SUFFIX 为默认 .example.com）时，
    # 允许 InstaBox 等沙盒平台分配的非 IP 预览域名进入管理登录页（仍强制密码登录）
    if (
        gw().DOMAIN_SUFFIX == ".example.com"
        and host
        and host not in ("127.0.0.1", "localhost", "::1")
        and not gw()._is_literal_ip(host)
        and not host.endswith(".example.com")
    ):
        return True
    # 已通过 /portal-<令牌> 获发签名 Cookie 的管理员，允许在预览域名等非朋友入口继续操作 /admin 与 /upstream/*
    if (
        check_cookie
        and not (gw()._is_public(request) and gw()._is_literal_ip(host))
        and gw()._admin_cookie_ok(request)
    ):
        return True
    return False


def _is_portal_login_allowed(request: Request) -> bool:
    if gw().GATEWAY_ADMIN_HOST:
        return gw()._is_admin_host(request) or gw()._local_admin(request)
    host = gw()._host_of(request)
    if host.endswith(".trycloudflare.com"):
        current = gw()._quick_host()
        return not current or host == current
    slug = gw()._slug_of(host)
    if slug and slug != gw().ADMIN_SLUG:
        return False
    return bool(host)


async def custom_login_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    return gw().HTMLResponse(gw().LOGIN_HTML, headers={"Cache-Control": "no-store"})


async def portal_login_page(request: Request, portal_token: str) -> Response:
    if not gw()._is_portal_login_allowed(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    expected = gw()._admin_portal_token()
    if not portal_token or not gw().hmac.compare_digest(portal_token.strip().encode(), expected.encode()):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/admin", status_code=302)
    return gw().HTMLResponse(gw().LOGIN_HTML, headers={"Cache-Control": "no-store"})


def _write_private_text(path: Path, content: str) -> None:
    """以尽可能收敛的权限（POSIX 0o600）原子写入敏感文本文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{gw().os.getpid()}.tmp")
    fd = gw().os.open(str(tmp), gw().os.O_WRONLY | gw().os.O_CREAT | gw().os.O_TRUNC, 0o600)
    try:
        gw().os.write(fd, content.encode("utf-8"))
    finally:
        gw().os.close(fd)
    with gw().contextlib.suppress(OSError):
        gw().os.chmod(tmp, 0o600)
    gw().os.replace(tmp, path)


def _is_trusted_proxy_peer(peer_host: str) -> bool:
    clean = (peer_host or "").strip().strip("[]")
    if not clean:
        return False
    try:
        addr = gw().ipaddress.ip_address(clean)
        if any(addr in net for net in gw()._LOCAL_PROXY_NETS):
            return True
        return any(addr in net for net in gw()._TRUSTED_PROXY_NETS)
    except ValueError:
        return False


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else ""
    if gw()._is_trusted_proxy_peer(peer):
        # Walk the chain from the trusted end. Stop at the first untrusted hop.
        forwarded = request.headers.get("x-forwarded-for", "")
        chain = forwarded or request.headers.get("cf-connecting-ip") or request.headers.get("x-real-ip", "")
        for hop in reversed(chain.split(",")):
            try:
                peer = str(gw().ipaddress.ip_address(hop.strip()))
            except ValueError:
                break
            if not gw()._is_trusted_proxy_peer(peer):
                break
    return peer or "unknown"


def _is_https_request(request: Request) -> bool:
    if (request.url.scheme or "").lower() == "https":
        return True
    peer = request.client.host if request.client else ""
    if not gw()._is_trusted_proxy_peer(peer):
        return False
    xfp = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    if xfp == "https":
        return True
    cf_vis = (request.headers.get("cf-visitor") or "").replace(" ", "").lower()
    return '"scheme":"https"' in cf_vis


def _login_blocked(ip: str) -> int:
    """返回剩余锁定秒数；0 表示未锁定。"""
    now = gw().time.time()
    ts = [t for t in gw()._LOGIN_FAILS.get(ip, []) if now - t < gw()._LOGIN_WINDOW]
    gw()._LOGIN_FAILS[ip] = ts
    if len(ts) < gw()._LOGIN_MAX_FAILS:
        return 0
    return int(gw()._LOGIN_WINDOW - (now - ts[0])) + 1


def _login_fail(ip: str) -> None:
    gw()._LOGIN_FAILS.setdefault(ip, []).append(gw().time.time())


def _login_success(ip: str) -> None:
    gw()._LOGIN_FAILS.pop(ip, None)


async def _resolve_login_role(
    payload: dict[str, Any], username: str, set_cookies: list[str] | None = None
) -> tuple[int, int | None]:
    uid_val: int | None = None
    data = payload.get("data")
    if isinstance(data, dict):
        if data.get("id") is not None:
            try:
                uid_val = int(data["id"])
            except (TypeError, ValueError):
                pass
        if data.get("role") is not None:
            try:
                return int(data["role"]), uid_val
            except (TypeError, ValueError):
                pass
        nested = data.get("user")
        if isinstance(nested, dict):
            if uid_val is None and nested.get("id") is not None:
                try:
                    uid_val = int(nested["id"])
                except (TypeError, ValueError):
                    pass
            if nested.get("role") is not None:
                try:
                    return int(nested["role"]), uid_val
                except (TypeError, ValueError):
                    pass
    if gw()._client is not None and set_cookies:
        cookie_hdr = "; ".join(c.split(";", 1)[0].strip() for c in set_cookies if "=" in c)
        if cookie_hdr:
            try:
                self_resp = await gw()._client.get(
                    f"{gw().UPSTREAM}/api/user/self",
                    headers={"Cookie": cookie_hdr},
                )
                if self_resp.status_code == 200:
                    sj = gw().json.loads(self_resp.content.decode("utf-8"))
                    sdata = sj.get("data") if isinstance(sj, dict) else None
                    if isinstance(sdata, dict):
                        if uid_val is None and sdata.get("id") is not None:
                            try:
                                uid_val = int(sdata["id"])
                            except (TypeError, ValueError):
                                pass
                        if sdata.get("role") is not None:
                            return int(sdata["role"]), uid_val
            except Exception:
                pass
    try:
        import sqlite3

        db = gw().os.getenv("GATEWAY_NEWAPI_DB") or "./new-api/one-api.db"
        if gw().Path(db).is_file():
            with gw().contextlib.closing(sqlite3.connect(db, timeout=5.0)) as c:
                row = c.execute(
                    "select role, id from users where username=? limit 1", (username,)
                ).fetchone()
            if row:
                if uid_val is None and row[1] is not None:
                    uid_val = int(row[1])
                if row[0] is not None:
                    return int(row[0]), uid_val
    except Exception:
        pass
    return (100 if username == "root" else 0), uid_val


def _admin_password() -> str:
    env_pw = (gw().os.getenv("GATEWAY_ADMIN_PASSWORD") or "").strip()
    if env_pw:
        return env_pw
    pw_file = gw().cache_store.storage_path().parent / ".admin_password"
    try:
        if pw_file.is_file():
            raw = pw_file.read_text(encoding="utf-8").strip()
            if raw:
                return raw
    except Exception:
        pass
    gen = gw().secrets.token_urlsafe(12)
    try:
        gw()._write_private_text(pw_file, gen)
        print(f"[gateway] generated initial admin password in {pw_file}", flush=True)
    except Exception:
        pass
    return gen


def _admin_portal_token() -> str:
    env_tok = (gw().os.getenv("GATEWAY_ADMIN_PORTAL_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    tok_file = gw().cache_store.storage_path().parent / ".admin_portal_token"
    try:
        if tok_file.is_file():
            raw = tok_file.read_text(encoding="utf-8").strip()
            if raw:
                return raw
    except Exception:
        pass
    gen = gw().secrets.token_hex(8)
    try:
        gw()._write_private_text(tok_file, gen)
        print(f"[gateway] generated private admin portal token in {tok_file}", flush=True)
    except Exception:
        pass
    return gen


async def gateway_login(request: Request) -> Response:
    if gw().GATEWAY_ADMIN_HOST and not gw()._is_admin_entry(request):
        return gw().admin_auth.missing()
    if not gw().same_origin_write(request, gw()._admin_auth.origin(request)):
        return gw().admin_auth.failure("拒绝跨源请求", 403)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError()
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)

    portal = str((body or {}).get("portal") or "").strip()
    portal_ok = bool(portal and gw().hmac.compare_digest(portal.encode(), gw()._admin_portal_token().encode()))
    if not gw()._is_admin_entry(request):
        if not (portal_ok and gw()._is_portal_login_allowed(request)):
            return gw().JSONResponse({"error": "not found"}, status_code=404)

    ip = gw()._client_ip(request)
    rate_key = f"{ip}:portal" if portal_ok else f"{ip}:login"
    wait = gw()._login_blocked(rate_key)
    if wait > 0:
        return gw()._oa_error(
            429,
            f"登录失败次数过多，请 {wait} 秒后再试。可在服务端查看 gateway/cache/.admin_password 或 .env 的 GATEWAY_ADMIN_PASSWORD。",
            "rate_limit_error",
        )

    pwd = str((body or {}).get("password") or "")
    if not pwd:
        return gw().JSONResponse({"success": False, "message": "请输入密码"}, status_code=400)

    store = gw().zy_db.get_store()
    state = store.admin_state()
    encoded = state["admin_password_hash"]
    if not await gw().asyncio.to_thread(gw().admin_auth.verify_password, pwd, encoded, "" if encoded else gw()._admin_password()):
        gw()._login_fail(rate_key)
        return gw().JSONResponse(
            {"success": False, "message": "密码错误，请重试"},
            status_code=401,
        )

    gw()._login_success(rate_key)
    if state != store.admin_state():
        return gw().admin_auth.failure("认证配置已变更，请重试")
    return gw()._admin_auth.first_factor(request, state, "password", body.get("trust_device") is True,
                                    legacy_portal=portal_ok and not gw().GATEWAY_ADMIN_HOST)


async def gateway_logout(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    csrf_deny = gw()._check_admin_csrf(request)
    if csrf_deny is not None:
        return csrf_deny
    raw = request.headers.get("cookie") or ""
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == gw()._ADMIN_COOKIE:
                gw()._ADMIN_SESSIONS.pop(v.strip(), None)
    secure = gw()._is_https_request(request)
    resp = gw().JSONResponse({"success": True})
    for name in ("gw_stepup", "gw_pre2fa", "gw_wa_chal"):
        resp.delete_cookie(name, secure=secure, httponly=True)
    resp.delete_cookie(gw()._ADMIN_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
    resp.delete_cookie(gw()._ADMIN_CSRF_COOKIE, path="/", secure=secure, httponly=False, samesite="lax")
    return resp


SLUG_ADMIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>朋友地址管理</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{min-height:100vh;padding:40px 20px;background:#f5f6f8;
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#1a1a1a}
.wrap{max-width:640px;margin:0 auto}
h1{font-size:24px;font-weight:600;margin-bottom:8px}
.desc{font-size:14px;color:#6b7280;margin-bottom:28px}
.card{background:#fff;border-radius:14px;padding:24px;margin-bottom:18px;box-shadow:0 2px 12px rgba(0,0,0,.05)}
.label{font-size:13px;color:#6b7280;margin-bottom:8px}
.url{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:15px;word-break:break-all;
background:#f0f4ff;border:1px solid #dbe4ff;border-radius:9px;padding:14px;color:#1d4ed8}
.row{display:flex;gap:10px;margin-top:14px;flex-wrap:wrap}
input{flex:1;min-width:180px;height:44px;padding:0 14px;font-size:15px;border:1px solid #dcdfe6;
border-radius:10px;outline:none}
input:focus{border-color:#3b82f6}
button{height:44px;padding:0 20px;font-size:14px;font-weight:500;border:none;border-radius:10px;
cursor:pointer;transition:background .2s}
.b1{background:#3b82f6;color:#fff}
.b1:hover{background:#2563eb}
.b2{background:#eef2ff;color:#3b82f6}
.b2:hover{background:#e0e7ff}
.b3{background:#f3f4f6;color:#374151}
.b3:hover{background:#e5e7eb}
button:disabled{opacity:.6;cursor:default}
.msg{margin-top:12px;font-size:13px;min-height:18px}
.ok{color:#10b981}.err{color:#ef4444}
.hint{font-size:12px;color:#9ca3af;margin-top:14px;line-height:1.7}
@media (prefers-color-scheme:dark){
body{background:#141414;color:#e5e5e5}
.card{background:#1e1e1e;box-shadow:0 2px 12px rgba(0,0,0,.4)}
.url{background:#1a2233;border-color:#2a3a55;color:#7ea6f0}
input{background:#262626;border-color:#3a3a3a;color:#e5e5e5}
.b3{background:#2a2a2a;color:#d1d5db}
.desc,.label,.hint{color:#8b8f96}
}
</style>
</head>
<body>
<div class="wrap">
  <a href="/dashboard/overview" style="display:inline-block;margin-bottom:14px;font-size:13px;color:#3b82f6;text-decoration:none">&#8592; 返回控制台</a>
  <h1>朋友地址管理</h1>
  <p class="desc">朋友入口走 Cloudflare 临时域名；换新后旧地址立即失效。</p>

  <div class="card">
    <div class="label">当前给朋友用的地址（临时域名·不含原域名）</div>
    <div class="url" id="cur">加载中...</div>
    <div class="row">
      <button class="b1" id="rotateBtn" onclick="rotate()">换一个临时域名</button>
      <button class="b2" onclick="copyUrl()">复制完整地址</button>
    </div>
    <div class="msg" id="msg"></div>
  </div>

  <div class="card">
    <div class="label">说明</div>
    <div class="hint">
      管理后台固定为 <b>https://admin.example.com</b>，永远不变。<br>
      朋友的临时域名完全不含 <code>example.com</code>，且只放行 <code>/v1/*</code>。<br>
      换新地址后，旧临时域名下一次请求即 404。<br>
      带 <code>-缓存</code> 后缀的模型不消耗调用次数。
    </div>
  </div>
</div>
<script>
function apiUrl(u){ return u ? u + '/v1' : ''; }
function showUrl(u){
  window.__quickUrl = u || '';
  document.getElementById('cur').textContent =
    u ? apiUrl(u) : '未启动（点击下方换一个即可生成）';
}
async function load(){
  try{
    var r = await fetch('/__gateway/quick-url');
    if(r.status === 401){ location.href = '/login'; return; }
    var j = await r.json();
    showUrl(j.url || '');
  }catch(e){
    document.getElementById('cur').textContent = '读取失败';
  }
}
async function rotate(){
  var btn = document.getElementById('rotateBtn');
  var m = document.getElementById('msg');
  var old = btn.textContent;
  btn.disabled = true;
  btn.textContent = '正在申请新临时隧道...';
  m.textContent = ''; m.className = 'msg';
  try{
    var r = await fetch('/__gateway/quick-url/rotate', {method: 'POST'});
    var j = await r.json().catch(function(){ return {}; });
    if(r.ok && j.success){
      showUrl(j.url);
      m.textContent = '已换新地址，旧地址立即失效';
      m.className = 'msg ok';
    }else{
      m.textContent = j.message || ('申请失败（HTTP ' + r.status + '）');
      m.className = 'msg err';
    }
  }catch(e){
    m.textContent = '网络错误，请重试';
    m.className = 'msg err';
  }
  btn.disabled = false;
  btn.textContent = old;
}
function copyUrl(){
  var t = document.getElementById('cur').textContent || '';
  var m = document.getElementById('msg');
  if(t.indexOf('http') !== 0){
    m.textContent = '还没有可复制的地址';
    m.className = 'msg err';
    return;
  }
  navigator.clipboard.writeText(t).then(function(){
    m.textContent = '已复制: ' + t;
    m.className = 'msg ok';
  }).catch(function(){
    m.textContent = '复制失败，请手动选中';
    m.className = 'msg err';
  });
}
load();
</script>
</body>
</html>"""


def _admin_secret() -> bytes:
    env_sec = (gw().os.getenv("GATEWAY_ADMIN_SECRET") or "").strip()
    if env_sec:
        return env_sec.encode("utf-8")
    sec_file = gw().cache_store.storage_path().parent / ".admin_secret"
    try:
        if sec_file.is_file():
            raw = sec_file.read_text(encoding="utf-8").strip()
            if raw:
                return raw.encode("utf-8")
        raw = gw().secrets.token_hex(32)
        gw()._write_private_text(sec_file, raw)
        return raw.encode("utf-8")
    except Exception:
        return gw()._EPHEMERAL_SECRET


def _csrf_token_for(admin_token: str) -> str:
    return gw().hmac.new(
        gw()._admin_secret(),
        f"csrf:{admin_token}".encode("utf-8"),
        gw().hashlib.sha256,
    ).hexdigest()[:32]


def _extract_cookie(request: Request, name: str) -> str:
    raw = request.headers.get("cookie") or ""
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == name:
                return v.strip()
    return ""


def _issue_admin_cookie(resp: Response, uid: int = 1, *, secure=False, mfa=False,
                        trust_device=False, ver=None, stepup=True) -> None:
    ttl = 30 * 86400 if trust_device else gw()._ADMIN_TTL
    if ver is None:
        ver = int(gw().zy_db.get_store().get_setting("admin_sessions_ver", "1"))
    secret = gw()._admin_secret()
    token = gw().admin_auth.sign(secret, "session", int(gw().time.time()) + ttl, uid=uid, ver=ver,
                            mfa=int(mfa), trust=trust_device)
    gw().admin_auth.cookie(resp, gw()._ADMIN_COOKIE, token, ttl, secure)
    resp.set_cookie(gw()._ADMIN_CSRF_COOKIE, gw()._csrf_token_for(token), max_age=ttl, httponly=False,
                    samesite="lax", secure=secure, path="/")
    if stepup:
        gw().admin_auth.issue_stepup(resp, secret, token, secure)


def _parse_admin_cookie(request: Request) -> tuple[bool, int | None]:
    token = (request.cookies.get(gw()._ADMIN_COOKIE, "") if hasattr(request, "cookies")
             else gw()._extract_cookie(request, gw()._ADMIN_COOKIE))
    if not token or (gw().GATEWAY_ADMIN_HOST and not (gw()._is_admin_host(request) or gw()._local_admin(request))):
        return False, None
    state = gw().zy_db.get_store().admin_state()
    ver = int(state["admin_sessions_ver"])
    data = gw().admin_auth.read_token(gw()._admin_secret(), token, "session")
    if data:
        if data["ver"] != ver or (gw().admin_auth.methods(state) and data["mfa"] != 1):
            return False, None
        return True, data["uid"]
    if ver != 1 or gw().admin_auth.methods(state) or gw().GATEWAY_ADMIN_HOST or not token.isascii():
        return False, None
    # Legacy v1 cookies are accepted only on the original unconfigured gateway.
    exp = gw()._ADMIN_SESSIONS.get(token)
    if exp:
        if gw().time.time() > exp:
            gw()._ADMIN_SESSIONS.pop(token, None)
            return False, None
        parts = token.split(".")
        if len(parts) == 3 and parts[0].isdigit():
            return True, int(parts[0])
        return True, None
    parts = token.split(".")
    if len(parts) == 3:
        uid_str, exp_str, sig = parts
        try:
            uid_val = int(uid_str)
            exp_ts = int(exp_str)
        except ValueError:
            return False, None
        if gw().time.time() > exp_ts:
            return False, None
        expected = gw().hmac.new(
            gw()._admin_secret(), f"{uid_str}.{exp_str}".encode("utf-8"), gw().hashlib.sha256
        ).hexdigest()
        if gw().hmac.compare_digest(sig, expected):
            return True, uid_val
        return False, None
    if len(parts) == 2:
        exp_str, sig = parts
        try:
            exp_ts = int(exp_str)
        except ValueError:
            return False, None
        if gw().time.time() > exp_ts:
            return False, None
        expected = gw().hmac.new(gw()._admin_secret(), exp_str.encode("utf-8"), gw().hashlib.sha256).hexdigest()
        return gw().hmac.compare_digest(sig, expected), None
    return False, None


def _admin_cookie_ok(request: Request) -> bool:
    ok, _ = gw()._parse_admin_cookie(request)
    return ok


async def slug_admin_page(request: Request) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().RedirectResponse(url="/login", status_code=302)
    return gw().HTMLResponse(gw().SLUG_ADMIN_HTML, headers={"Cache-Control": "no-store"})


async def slug_get(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        cur = gw().SLUG_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        cur = ""
    fixed_url = (
        f"https://{cur}{gw().DOMAIN_SUFFIX}/v1"
        if cur and gw().DOMAIN_SUFFIX and gw().DOMAIN_SUFFIX != ".example.com"
        else ""
    )
    return gw().JSONResponse(
        {
            "success": True,
            "slug": cur,
            "domain_suffix": gw().DOMAIN_SUFFIX,
            "url": fixed_url,
        }
    )


async def slug_set(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        return gw().JSONResponse({"success": False, "message": "请求格式错误"}, status_code=400)
    slug = str(body.get("slug") or "").strip().lower()
    if not gw().re.match(r"^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$", slug):
        return gw().JSONResponse(
            {"success": False, "message": "名字只能用 3-32 位小写字母、数字、连字符，首尾须为字母或数字"},
            status_code=400,
        )
    try:
        gw().SLUG_FILE.parent.mkdir(parents=True, exist_ok=True)
        gw().SLUG_FILE.write_text(slug, encoding="ascii")
    except Exception as exc:  # noqa: BLE001
        return gw().JSONResponse({"success": False, "message": f"写入失败: {exc}"}, status_code=500)
    return gw().JSONResponse({"success": True, "slug": slug})


def _resolve_cloudflared_exe() -> str | None:
    raw = str(gw().CLOUDFLARED_EXE).strip()
    if not raw:
        return None
    cand = gw().Path(raw)
    if cand.is_file():
        return str(cand)
    if any(sep in raw for sep in ("/", "\\")):
        return None
    return gw().shutil.which(raw)


def _terminate_proc(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except gw().subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        pass


def _stop_quick_tunnels(*, keep_pids: set[int] | None = None) -> None:
    """只停止 quick tunnel（--url），绝不碰命名隧道，且支持保留指定新进程 PID。"""
    keep = {int(p) for p in (keep_pids or set()) if p}
    if gw()._QUICK_PROC is not None and gw()._QUICK_PROC.pid not in keep:
        gw()._terminate_proc(gw()._QUICK_PROC)
        gw()._QUICK_PROC = None

    if gw().os.name == "nt":
        keep_filter = ""
        if keep:
            joined = ",".join(str(p) for p in sorted(keep))
            keep_filter = f" -and ($_.ProcessId -notin @({joined}))"
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*--url {gw().QUICK_TUNNEL_TARGET}*' "
            f"-and $_.CommandLine -notlike '*tunnel*run*'{keep_filter} }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        try:
            gw().subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                timeout=15,
            )
        except Exception:
            pass
    else:
        pgrep_bin = gw().shutil.which("pgrep")
        if pgrep_bin:
            try:
                res = gw().subprocess.run(
                    [pgrep_bin, "-f", f"cloudflared.*--url {gw().QUICK_TUNNEL_TARGET}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                for line in (res.stdout or "").splitlines():
                    try:
                        pid = int(line.strip())
                    except ValueError:
                        continue
                    if pid in keep or pid == gw().os.getpid():
                        continue
                    try:
                        gw().os.kill(pid, gw().signal.SIGTERM)
                    except OSError:
                        pass
            except Exception:
                pass
        elif not keep:
            pkill_bin = gw().shutil.which("pkill")
            if pkill_bin:
                try:
                    gw().subprocess.run(
                        [pkill_bin, "-f", f"cloudflared.*--url {gw().QUICK_TUNNEL_TARGET}"],
                        capture_output=True,
                        timeout=5,
                    )
                except Exception:
                    pass


def _next_quick_log_file() -> Path:
    alt = gw().QUICK_LOG_FILE.with_name(f"{gw().QUICK_LOG_FILE.stem}.alt{gw().QUICK_LOG_FILE.suffix}")
    if gw()._ACTIVE_QUICK_LOG == gw().QUICK_LOG_FILE:
        return alt
    return gw().QUICK_LOG_FILE


def _start_quick_tunnel(log_file: Path | None = None) -> tuple[bool, str, Path]:
    """清空代理变量后后台拉起 quick tunnel，日志写进目标 log_file。"""
    target_log = log_file or gw().QUICK_LOG_FILE
    exe = gw()._resolve_cloudflared_exe()
    if not exe:
        return (
            False,
            "未检测到 cloudflared 可执行文件，请先安装 cloudflared（或设置环境变量 GATEWAY_CLOUDFLARED_EXE）。",
            target_log,
        )

    env = gw().os.environ.copy()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    env["NO_PROXY"] = "*"
    try:
        target_log.parent.mkdir(parents=True, exist_ok=True)
        target_log.write_text("", encoding="utf-8")
    except Exception:
        pass

    popen_kwargs: dict[str, Any] = {
        "env": env,
        "stdin": gw().subprocess.DEVNULL,
        "stdout": gw().subprocess.DEVNULL,
        "stderr": gw().subprocess.DEVNULL,
    }
    exe_path = gw().Path(exe)
    if exe_path.parent.is_dir():
        popen_kwargs["cwd"] = str(exe_path.parent)
    if gw().os.name == "nt":
        popen_kwargs["creationflags"] = getattr(gw().subprocess, "CREATE_NO_WINDOW", 0)
    else:
        popen_kwargs["start_new_session"] = True

    try:
        gw()._QUICK_PROC = gw().subprocess.Popen(
            [
                exe,
                "tunnel",
                "--no-autoupdate",
                "--edge-ip-version", "4",
                "--protocol", "http2",
                "--logfile", str(target_log),
                "--url", gw().QUICK_TUNNEL_TARGET,
            ],
            **popen_kwargs,
        )
        gw()._ACTIVE_QUICK_LOG = target_log
    except OSError as exc:
        gw()._QUICK_PROC = None
        return False, f"启动 cloudflared 失败: {exc}", target_log
    return True, "", target_log


def _wait_quick_url(timeout: float = 20.0, log_file: Path | None = None) -> str:
    """从 quick tunnel 日志里等出 https://xxx.trycloudflare.com 并原子落盘。"""
    src_log = log_file or gw()._ACTIVE_QUICK_LOG or gw().QUICK_LOG_FILE
    deadline = gw().time.time() + timeout
    while gw().time.time() < deadline:
        if gw()._QUICK_PROC is not None and gw()._QUICK_PROC.poll() is not None:
            break
        try:
            text = src_log.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            text = ""
        match = gw()._QUICK_URL_RE.search(text)
        if match:
            url = match.group(0).rstrip("/")
            try:
                gw().QUICK_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = gw().QUICK_URL_FILE.with_suffix(gw().QUICK_URL_FILE.suffix + ".tmp")
                tmp.write_text(url, encoding="utf-8")
                gw().os.replace(tmp, gw().QUICK_URL_FILE)
            except Exception:
                pass
            return url
        gw().time.sleep(0.5)
    return ""


def _finish_quick_cleanup(old_proc: subprocess.Popen[bytes] | None, keep_pids: set[int]) -> None:
    if old_proc is not None and old_proc.pid not in keep_pids:
        gw()._terminate_proc(old_proc)
    gw()._stop_quick_tunnels(keep_pids=keep_pids)


def _rotate_quick_tunnel(delay_stop: float = 0.0) -> tuple[str, str]:
    old_proc = gw()._QUICK_PROC
    old_log = gw()._ACTIVE_QUICK_LOG
    new_log = gw()._next_quick_log_file() if delay_stop > 0 else gw().QUICK_LOG_FILE
    if delay_stop <= 0:
        gw()._stop_quick_tunnels()
    ok, err, used_log = gw()._start_quick_tunnel(new_log)
    if not ok:
        if delay_stop > 0:
            gw()._QUICK_PROC = old_proc
            gw()._ACTIVE_QUICK_LOG = old_log
        return "", err
    new_proc = gw()._QUICK_PROC
    url = gw()._wait_quick_url(20.0, log_file=used_log)
    if not url:
        if new_proc is not None and new_proc is not old_proc:
            gw()._terminate_proc(new_proc)
        if delay_stop > 0:
            gw()._QUICK_PROC = old_proc
            gw()._ACTIVE_QUICK_LOG = old_log
        return "", f"20 秒内没拿到新临时地址，请查看日志：{used_log}"
    keep = {new_proc.pid} if new_proc is not None else set()
    if delay_stop > 0:
        t = gw().threading.Timer(delay_stop, gw()._finish_quick_cleanup, args=(old_proc, keep))
        t.daemon = True
        t.start()
    else:
        gw()._stop_quick_tunnels(keep_pids=keep)
    return url, ""


async def quick_url_get(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    url = gw()._read_quick_url()
    return gw().JSONResponse(
        {"success": True, "url": url, "api_url": f"{url}/v1" if url else ""}
    )


async def quick_url_rotate(request: Request) -> Response:
    deny = gw()._require_admin_api(request)
    if deny is not None:
        return deny
    from_quick = gw()._host_of(request).endswith(".trycloudflare.com")
    url, err = await gw().asyncio.to_thread(gw()._rotate_quick_tunnel, 5.0 if from_quick else 0.0)
    if not url:
        status = 503 if "未检测到 cloudflared" in err or "启动 cloudflared 失败" in err else 504
        return gw().JSONResponse({"success": False, "message": err}, status_code=status)
    portal_url = f"{url}/portal-{gw()._admin_portal_token()}"
    return gw().JSONResponse(
        {
            "success": True,
            "url": url,
            "api_url": f"{url}/v1",
            "portal_url": portal_url,
            "rotated_from_quick": from_quick,
        }
    )


def _check_admin_csrf(request: Request) -> Response | None:
    if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
        return None
    host_hdr = (request.headers.get("host") or request.url.netloc).strip()
    expected_scheme = "https" if gw()._is_https_request(request) else (request.url.scheme or "http").lower()
    if not gw().same_origin_write(request, f"{expected_scheme}://{host_hdr}"):
        return gw().JSONResponse({"success": False, "message": "拒绝跨源请求"}, status_code=403)
    csrf_cookie = gw()._extract_cookie(request, gw()._ADMIN_CSRF_COOKIE)
    token = request.cookies.get(gw()._ADMIN_COOKIE, "")
    if token and gw().admin_auth.read_token(gw()._admin_secret(), token, "session"):
        if not gw().hmac.compare_digest(csrf_cookie.encode(), gw()._csrf_token_for(token).encode()):
            return gw().admin_auth.failure("CSRF 校验失败，请刷新页面重试", 403)
    if csrf_cookie:
        csrf_hdr = (request.headers.get("x-csrf-token") or "").strip()
        if not csrf_hdr or not gw().hmac.compare_digest(csrf_hdr.encode(), csrf_cookie.encode()):
            return gw().JSONResponse({"success": False, "message": "CSRF 校验失败，请刷新页面重试"}, status_code=403)
    return None


def _require_admin_api(request: Request) -> Response | None:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        return gw().JSONResponse({"success": False, "message": "未登录"}, status_code=401)
    csrf_deny = gw()._check_admin_csrf(request)
    if csrf_deny is not None:
        return csrf_deny
    return None


MY_QUOTA_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>我的额度查询 - Yunma-Kitchen</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f7fa; color: #111827; padding: 28px 16px; }
  .wrap { max-width: 780px; margin: 0 auto; }
  .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 14px; padding: 18px 20px; margin-bottom: 16px; }
  h1 { margin: 0 0 6px; font-size: 20px; }
  .sub { color: #6b7280; font-size: 13px; margin-bottom: 16px; }
  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  input { flex: 1; min-width: 240px; padding: 10px 12px; border: 1px solid #d1d5db; border-radius: 9px; font-size: 14px; font-family: ui-monospace, monospace; }
  button { padding: 10px 18px; border-radius: 9px; border: 0; background: #2563eb; color: #fff; font-size: 14px; font-weight: 600; cursor: pointer; }
  button:disabled { opacity: .6; cursor: default; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }
  th, td { padding: 9px 10px; border-bottom: 1px solid #e5e7eb; text-align: left; }
  th { color: #6b7280; font-weight: 600; font-size: 12px; }
  .mono { font-family: ui-monospace, monospace; font-size: 12px; }
  .tag { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 12px; font-weight: 600; }
  .ok { background: #dcfce7; color: #166534; }
  .warn { background: #fef3c7; color: #92400e; }
  .err { background: #fee2e2; color: #991b1b; }
  .hidden { display: none; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>我的 API 额度查询</h1>
    <div class="sub">输入你自己的 sk- 密钥，查看剩余调用次数、联网搜索权限与模型冷却状态</div>
    <form id="f" class="row">
      <input id="k" type="password" placeholder="粘贴你的 sk-... 密钥" autocomplete="off" />
      <button id="btn" type="submit">查询额度</button>
    </form>
    <div id="msg" style="margin-top:10px;font-size:13px;color:#dc2626"></div>
  </div>
  <div id="res" class="card hidden"></div>
</div>
<script>
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
$('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const key = $('k').value.trim();
  $('msg').textContent = '';
  $('res').classList.add('hidden');
  if (!key) { $('msg').textContent = '请输入 sk- 密钥'; return; }
  $('btn').disabled = true;
  try {
    const r = await fetch('/__gateway/my-quota', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({key})
    });
    const d = await r.json();
    if (!r.ok || !d.success) throw new Error(d.message || '查询失败');
    const st = d.stats || {};
    const rows = d.models || [];
    $('res').innerHTML = `
      <div class="row" style="justify-content:space-between;margin-bottom:10px">
        <div><b>${esc(d.name)}</b> <span class="tag ${d.allow_web_search ? 'ok' : 'warn'}">${d.allow_web_search ? '允许联网搜索' : '禁止联网搜索'}</span></div>
        <div style="font-size:12px;color:#6b7280">累计请求 ${esc(st.total ?? 0)} · 成功 ${esc(st.ok ?? 0)} · Token ${esc(st.total_tokens ?? 0)}</div>
      </div>
      <table>
        <thead><tr><th>模型</th><th>已用</th><th>上限</th><th>剩余</th><th>状态</th></tr></thead>
        <tbody>
          ${rows.map(m => `<tr>
            <td class="mono">${esc(m.model)}</td>
            <td>${esc(m.used)}</td>
            <td>${esc(m.limit)}</td>
            <td><b>${esc(m.remaining)}</b></td>
            <td>${m.cooldown_remaining > 0 ? `<span class="tag warn">冷却中 ${esc(m.cooldown_remaining)}s</span>` : (m.remaining > 0 ? '<span class="tag ok">可用</span>' : '<span class="tag err">已耗尽</span>')}</td>
          </tr>`).join('') || '<tr><td colspan="5">暂无模型数据</td></tr>'}
        </tbody>
      </table>`;
    $('res').classList.remove('hidden');
  } catch (err) {
    $('msg').textContent = err && err.message ? err.message : String(err);
  } finally {
    $('btn').disabled = false;
  }
});
</script>
</body>
</html>"""


def _rewrite_upstream_html(raw: bytes) -> bytes:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    if "__AISTUDIO_BASE__" not in text:
        inject = (
            "<script>window.__AISTUDIO_BASE__='/upstream';"
            "(function(){if(window.__EGG_CSRF_HOOK__)return;window.__EGG_CSRF_HOOK__=1;"
            "var of=window.fetch;if(!of)return;"
            "window.fetch=function(input,init){init=init||{};"
            "var m=String((init.method)||(input&&input.method)||'GET').toUpperCase();"
            "if(m!=='GET'&&m!=='HEAD'&&m!=='OPTIONS'){"
            "var cm=document.cookie.match(/(?:^|; )gw_csrf=([^;]*)/);"
            "if(cm){var h=new Headers(init.headers||(input&&input.headers)||undefined);"
            "if(!h.has('X-CSRF-Token'))h.set('X-CSRF-Token',decodeURIComponent(cm[1]));"
            "init=Object.assign({},init,{headers:h});}}"
            "return of.call(this,input,init);};})();</script>"
        )
        if "<head>" in text:
            text = text.replace("<head>", f"<head>\n    {inject}", 1)
        else:
            text = inject + text
    for prefix in ("/assets/", "/static/"):
        text = text.replace(f'"{prefix}', f'"/upstream{prefix}')
        text = text.replace(f"'{prefix}", f"'/upstream{prefix}")
    return text.encode("utf-8")


async def _handle_upstream_console(request: Request, subpath: str) -> Response:
    if not gw()._is_admin_entry(request):
        return gw().JSONResponse({"error": "not found"}, status_code=404)
    if not gw()._admin_cookie_ok(request):
        accept = (request.headers.get("accept") or "").lower()
        if request.method in ("GET", "HEAD") and "text/html" in accept:
            return gw().RedirectResponse(url="/login", status_code=302)
        return gw().JSONResponse({"success": False, "message": "未登录"}, status_code=401)
    csrf_deny = gw()._check_admin_csrf(request)
    if csrf_deny is not None:
        return csrf_deny

    assert gw()._client is not None
    clean_sub = subpath.lstrip("/")
    target = f"{gw().UPSTREAM}/{clean_sub}" if clean_sub else f"{gw().UPSTREAM}/"
    if request.url.query:
        target += "?" + request.url.query

    fwd = gw()._fwd_headers(request)
    fwd.pop("cookie", None)
    fwd["X-Relay-Source"] = "sumo-gateway"
    has_auth = any(k.lower() == "authorization" for k in fwd)
    if not has_auth:
        tok = gw()._upstream_admin_token()
        if tok:
            fwd["Authorization"] = f"Bearer {tok}"

    body = await request.body()
    try:
        resp = await gw()._client.request(
            request.method,
            target,
            headers=fwd,
            content=body,
            timeout=60.0,
        )
    except Exception as exc:
        accept = (request.headers.get("accept") or "").lower()
        if request.method in ("GET", "HEAD") and "text/html" in accept:
            err_html = (
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<body style='font-family:sans-serif;padding:36px;background:#f5f7fa;color:#111827'>"
                "<div style='max-width:560px;margin:40px auto;background:#fff;border:1px solid #e5e7eb;"
                "border-radius:14px;padding:24px'>"
                "<h2 style='margin:0 0 10px'>无法连接本地反代 (aistudio-api)</h2>"
                f"<p style='color:#6b7280;font-size:14px;line-height:1.6'>当前上游地址：<code>{gw().html.escape(gw().UPSTREAM)}</code><br>"
                f"错误信息：{gw().html.escape(str(exc)[:200])}</p>"
                "<p style='font-size:13px;color:#4b5563'>请确认 aistudio-api 已启动，或检查 .env 中的 "
                "<code>GATEWAY_UPSTREAM</code> 配置。</p>"
                "<button onclick='location.reload()' style='padding:8px 16px;border:0;border-radius:8px;"
                "background:#2563eb;color:#fff;cursor:pointer'>重试连接</button>"
                "</div></body></html>"
            )
            return gw().HTMLResponse(err_html, status_code=502)
        return gw().JSONResponse(
            {"error": {"message": f"无法连接上游控制台 ({gw().UPSTREAM}): {str(exc)[:160]}"}},
            status_code=502,
        )

    out_headers = gw()._back_headers(resp)
    for k in list(out_headers.keys()):
        if k.lower() in ("x-frame-options", "content-security-policy", "content-length"):
            out_headers.pop(k, None)

    loc = out_headers.get("location") or out_headers.get("Location")
    if loc and loc.startswith("/") and not loc.startswith("//") and not loc.startswith("/upstream"):
        out_headers.pop("location", None)
        out_headers.pop("Location", None)
        out_headers["Location"] = "/upstream" + loc

    content = resp.content
    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/html" in ctype:
        content = gw()._rewrite_upstream_html(content)
        out_headers["Cache-Control"] = "no-store"

    return gw().Response(
        content=content,
        status_code=resp.status_code,
        headers=out_headers,
    )
