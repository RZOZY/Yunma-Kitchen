"""Generates a zero-dependency Windows .bat/.ps1 script for local official AI Studio login & auto-sync.

Runs the user's real local Chrome or Edge on Windows inside a clean ephemeral profile per account
(full YubiKey / Passkey support, 0ms latency, trusted local fingerprint & IP, zero cross-account residue),
captures the full GGGateway AccountCookieJar credential set (including OSID / __Secure-OSID / LSID /
__Host-1/3PLSID / SAPISID / __Secure-1/3PAPISID / __Secure-1/3PSID / __Secure-1/3PSIDTS / SIDCC /
__Secure-1/3PSIDCC) plus live DOM email & /u/ authUser index via CDP, and pushes them to the Yunma-Kitchen
gateway using a stateless HMAC-SHA256 signed Sync Token reusable across unlimited accounts within its 2h TTL.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import secrets
import threading
import time
from typing import Any

from . import db
from .token_crypto import get_portal_secret

_TOKEN_PREFIX = "zysync_"
_TOKEN_SCOPE = "local_login_sync"
_TOKEN_LOCK = threading.Lock()
_BURNED_NONCES: dict[str, float] = {}


def _current_sync_ver(store: db.ZyStore | None = None) -> str:
    active_store = store
    if active_store is None:
        try:
            active_store = db.get_store()
        except Exception:
            active_store = None
    if active_store is not None:
        try:
            val = str(active_store.get_setting("admin_sync_ver", "1") or "1").strip()
            return val or "1"
        except Exception:
            return "1"
    return "1"


def revoke_all_sync_tokens(store: db.ZyStore | None = None) -> str:
    """Increment admin_sync_ver so all previously downloaded .bat sync tokens are immediately revoked."""
    active_store = store or db.get_store()
    cur = _current_sync_ver(active_store)
    try:
        nxt = str(int(cur) + 1)
    except ValueError:
        nxt = str(int(time.time()))
    active_store.set_settings({"admin_sync_ver": nxt})
    return nxt


def _sign_sync_payload(b64_body: str, *, domain: str = "zysync-v2") -> str:
    mac = hmac.new(
        get_portal_secret(),
        f"{domain}:{b64_body}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return mac[:32]


def issue_sync_token(
    *,
    ttl_seconds: int = 7200,
    name_prefix: str = "Google",
    store: db.ZyStore | None = None,
) -> dict[str, Any]:
    now = time.time()
    ttl_seconds = max(0, min(86400, int(ttl_seconds)))
    clean_prefix = (name_prefix or "Google").strip()[:64] or "Google"
    ver = _current_sync_ver(store)
    payload = {
        "n": secrets.token_urlsafe(14),
        "exp": round(now + float(ttl_seconds), 3),
        "pfx": clean_prefix,
        "v": ver,
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    b64_body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = _sign_sync_payload(b64_body)
    token = f"{_TOKEN_PREFIX}{b64_body}.{sig}"
    return {"token": token, "expires_in": ttl_seconds}


def consume_sync_token(
    token: str,
    *,
    burn: bool = False,
    store: db.ZyStore | None = None,
) -> dict[str, Any] | None:
    raw_tok = (token or "").strip()
    if not raw_tok.startswith(_TOKEN_PREFIX) or len(raw_tok) > 512 or not raw_tok.isascii():
        return None
    rest = raw_tok[len(_TOKEN_PREFIX):]
    if "." not in rest:
        return None
    b64_body, sig = rest.rsplit(".", 1)
    if not b64_body or len(sig) != 32:
        return None
    expected_sig = _sign_sync_payload(b64_body)
    if not hmac.compare_digest(sig, expected_sig):
        return None
    pad = "=" * ((4 - len(b64_body) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(b64_body + pad).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    nonce = str(data.get("n") or "").strip()
    try:
        exp = float(data.get("exp") or 0.0)
    except (TypeError, ValueError):
        return None
    now = time.time()
    if not nonce or not math.isfinite(exp) or exp <= now:
        return None

    active_store = store
    if active_store is None:
        try:
            active_store = db.get_store()
        except Exception:
            active_store = None

    expected_ver = _current_sync_ver(active_store)
    tok_ver = str(data.get("v") or "1").strip() or "1"
    if tok_ver != expected_ver:
        return None

    with _TOKEN_LOCK:
        for k in [k for k, e in _BURNED_NONCES.items() if e <= now]:
            _BURNED_NONCES.pop(k, None)
        if nonce in _BURNED_NONCES:
            return None
        if active_store is not None and active_store.is_nonce_consumed(_TOKEN_SCOPE, nonce):
            return None
        if burn:
            if active_store is not None:
                if not active_store.consume_once_nonce(_TOKEN_SCOPE, nonce, exp):
                    return None
            _BURNED_NONCES[nonce] = exp

    return {
        "exp": exp,
        "name_prefix": str(data.get("pfx") or "Google").strip() or "Google",
        "nonce": nonce,
        "ver": tok_ver,
    }


def render_windows_ps1(*, gateway_url: str, sync_token: str, name_prefix: str = "Google") -> str:
    """Render a self-contained PowerShell 5.1+ script with clean ephemeral profiles & multi-account loop."""
    gw = gateway_url.rstrip("/")
    safe_prefix = name_prefix.replace("'", "''")
    return rf"""# 雲妈小锅饭 本地官方 AI Studio 多号连抓自动同步工具（洁净沙盒 / 2h 可重用令牌 / 全量 OSID+CDP）
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$GatewayUrl = '{gw}'
$SyncToken = '{sync_token}'
$NamePrefix = '{safe_prefix}'

Write-Host '======================================================' -ForegroundColor Cyan
Write-Host '  雲妈小锅饭 · 本地 AI Studio 多账号连抓工具' -ForegroundColor Yellow
Write-Host '  * 全新洁净沙盒 + 彻底阻断 Chrome DBSC 硬件绑定 (防 2h 掉线)' -ForegroundColor Green
Write-Host '  * Firefox 152 指纹对齐，支持通行密钥 / YubiKey，2h 无限连抓' -ForegroundColor Green
Write-Host '======================================================' -ForegroundColor Cyan
Write-Host ''

$candidates = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${{env:ProgramFiles(x86)}}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
    "${{env:ProgramFiles(x86)}}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe"
)
$browser = $candidates | Where-Object {{ Test-Path $_ }} | Select-Object -First 1
if (-not $browser) {{
    Write-Host '[错误] 未在本机找到 Chrome 或 Microsoft Edge 浏览器。' -ForegroundColor Red
    Read-Host '按回车退出'
    exit 1
}}

function Test-LocalPortFree([int]$port) {{
    try {{
        $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $port)
        $listener.Start()
        $listener.Stop()
        return $true
    }} catch {{
        return $false
    }}
}}

function Get-FreeCdpPort() {{
    foreach ($p in 9230..9265) {{
        if (Test-LocalPortFree $p) {{ return $p }}
    }}
    return 9230
}}

function Invoke-CdpCommand([string]$debuggerWsUrl, [string]$method, [string]$paramsJson = '{{}}') {{
    if (-not $debuggerWsUrl) {{ return $null }}
    $ws = New-Object System.Net.WebSockets.ClientWebSocket
    $cts = New-Object System.Threading.CancellationTokenSource(6000)
    try {{
        $ws.ConnectAsync([Uri]$debuggerWsUrl, $cts.Token).GetAwaiter().GetResult() | Out-Null
        $cmd = '{{"id":1,"method":"' + $method + '","params":' + $paramsJson + '}}'
        $sendBytes = [System.Text.Encoding]::UTF8.GetBytes($cmd)
        $seg = New-Object System.ArraySegment[byte](,$sendBytes)
        $ws.SendAsync($seg, [System.Net.WebSockets.WebSocketMessageType]::Text, $true, $cts.Token).GetAwaiter().GetResult() | Out-Null

        $buf = New-Object byte[] 65536
        for ($frame = 0; $frame -lt 14; $frame++) {{
            $ms = New-Object System.IO.MemoryStream
            do {{
                $rseg = New-Object System.ArraySegment[byte](,$buf)
                $res = $ws.ReceiveAsync($rseg, $cts.Token).GetAwaiter().GetResult()
                if ($res.MessageType -eq [System.Net.WebSockets.WebSocketMessageType]::Close) {{ return $null }}
                if ($res.Count -gt 0) {{ $ms.Write($buf, 0, $res.Count) }}
            }} while (-not $res.EndOfMessage)
            $jsonText = [System.Text.Encoding]::UTF8.GetString($ms.ToArray())
            if (-not $jsonText) {{ continue }}
            $obj = $jsonText | ConvertFrom-Json
            if ($obj -and $obj.id -eq 1) {{
                return $obj.result
            }}
        }}
        return $null
    }} catch {{
        return $null
    }} finally {{
        try {{ $ws.Dispose() }} catch {{}}
        try {{ $cts.Dispose() }} catch {{}}
    }}
}}

# GGGateway AccountCookieJar 全量鉴权集合（含 OSID / __Secure-OSID / LSID / __Host-1/3PLSID）
$CoreNames = @(
    'SID','HSID','SSID','APISID','SAPISID',
    'OSID','__Secure-OSID',
    '__Secure-1PSID','__Secure-3PSID',
    '__Secure-1PAPISID','__Secure-3PAPISID',
    '__Secure-1PSIDTS','__Secure-3PSIDTS',
    'SIDCC','__Secure-1PSIDCC','__Secure-3PSIDCC'
)
$AccountHostNames = @('LSID','__Host-1PLSID','__Host-3PLSID','__Host-GAPS','ACCOUNT_CHOOSER')
$Firefox152Ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:152.0) Gecko/20100101 Firefox/152.0'

function Disable-DbscOnPages([int]$CdpPort) {{
    try {{
        $ver = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/version" -TimeoutSec 2
        if ($ver -and $ver.webSocketDebuggerUrl) {{
            Invoke-CdpCommand $ver.webSocketDebuggerUrl 'Target.setDiscoverTargets' '{{"discover":true}}' | Out-Null
            Invoke-CdpCommand $ver.webSocketDebuggerUrl 'Target.setAutoAttach' '{{"autoAttach":true,"waitForDebuggerOnStart":false,"flatten":true}}' | Out-Null
            Invoke-CdpCommand $ver.webSocketDebuggerUrl 'Network.enableDeviceBoundSessions' '{{"enable":false}}' | Out-Null
        }}
        $pages = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/list" -TimeoutSec 2
        $uaOverride = ConvertTo-Json -InputObject @{{
            userAgent = $Firefox152Ua
            platform = 'Win32'
            userAgentMetadata = @{{
                brands = @()
                fullVersionList = @()
                platform = 'Windows'
                platformVersion = '10.0.0'
                architecture = 'x86'
                model = ''
                mobile = $false
            }}
        }} -Depth 5 -Compress
        foreach ($p in $pages) {{
            if (($p.type -in @('page', 'popup', 'other', 'iframe')) -and $p.webSocketDebuggerUrl) {{
                Invoke-CdpCommand $p.webSocketDebuggerUrl 'Target.setAutoAttach' '{{"autoAttach":true,"waitForDebuggerOnStart":false,"flatten":true}}' | Out-Null
                Invoke-CdpCommand $p.webSocketDebuggerUrl 'Network.enable' '{{}}' | Out-Null
                Invoke-CdpCommand $p.webSocketDebuggerUrl 'Network.enableDeviceBoundSessions' '{{"enable":false}}' | Out-Null
                Invoke-CdpCommand $p.webSocketDebuggerUrl 'Emulation.setUserAgentOverride' $uaOverride | Out-Null
            }}
        }}
    }} catch {{}}
}}

function Collect-CleanGoogleCookies([int]$CdpPort) {{
    $rawAll = @()
    try {{
        $ver = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/version" -TimeoutSec 2
        if ($ver -and $ver.webSocketDebuggerUrl) {{
            $r1 = Invoke-CdpCommand $ver.webSocketDebuggerUrl 'Storage.getCookies' '{{}}'
            if ($r1 -and $r1.cookies) {{ $rawAll += $r1.cookies }}
        }}
    }} catch {{}}

    $activePageWs = $null
    $activePageUrl = ''
    try {{
        $pages = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/list" -TimeoutSec 2
        $orderedPages = @()
        foreach ($p in $pages) {{
            if ($p.type -eq 'page' -and $p.webSocketDebuggerUrl -and ($p.url -like '*aistudio.google.com*')) {{
                $orderedPages += $p
            }}
        }}
        foreach ($p in $pages) {{
            if ($p.type -eq 'page' -and $p.webSocketDebuggerUrl -and ($p.url -like '*google.com*') -and ($p.url -notlike '*aistudio.google.com*')) {{
                $orderedPages += $p
            }}
        }}
        $targetPages = $orderedPages | Select-Object -First 2
        if ($targetPages.Count -gt 0) {{
            $activePageWs = [string]$targetPages[0].webSocketDebuggerUrl
            $activePageUrl = [string]$targetPages[0].url
        }}
        $urlsParam = '{{"urls":["https://aistudio.google.com/","https://aistudio.google.com/prompts/new_chat","https://accounts.google.com/","https://www.google.com/","https://makersuite.google.com/","https://alkalimakersuite-pa.clients6.google.com/"]}}'
        foreach ($tp in $targetPages) {{
            $rp1 = Invoke-CdpCommand $tp.webSocketDebuggerUrl 'Storage.getCookies' '{{}}'
            if ($rp1 -and $rp1.cookies) {{ $rawAll += $rp1.cookies }}
            $r2 = Invoke-CdpCommand $tp.webSocketDebuggerUrl 'Network.getCookies' $urlsParam
            if ($r2 -and $r2.cookies) {{ $rawAll += $r2.cookies }}
            $r3 = Invoke-CdpCommand $tp.webSocketDebuggerUrl 'Network.getAllCookies' '{{}}'
            if ($r3 -and $r3.cookies) {{ $rawAll += $r3.cookies }}
        }}
    }} catch {{}}

    $byKey = @{{}}
    $byName = @{{}}
    foreach ($c in $rawAll) {{
        $dom = ([string]$c.domain).ToLower()
        $name = [string]$c.name
        $val = [string]$c.value
        if (-not $name -or -not $val) {{ continue }}
        $path = if ($c.path) {{ [string]$c.path }} else {{ '/' }}
        $isCoreDom = ($dom -eq '.google.com' -or $dom -eq 'google.com' -or $dom -eq 'aistudio.google.com' -or $dom -eq '.aistudio.google.com' -or $dom -eq 'makersuite.google.com' -or $dom -eq '.makersuite.google.com')
        $isAccDom = ($dom -eq 'accounts.google.com' -or $dom -eq '.accounts.google.com')
        if (($isCoreDom -and ($CoreNames -contains $name)) -or ($isAccDom -and ($AccountHostNames -contains $name))) {{
            $item = @{{
                domain = [string]$c.domain
                expirationDate = $c.expires
                hostOnly = [bool]$c.hostOnly
                httpOnly = [bool]$c.httpOnly
                name = $name
                path = $path
                sameSite = $c.sameSite
                secure = [bool]$c.secure
                session = (-not $c.expires -or $c.expires -le 0)
                value = $val
            }}
            $byKey["$name|$dom|$path"] = $item
            if (-not $byName.ContainsKey($name) -or $dom -eq 'aistudio.google.com' -or $dom -eq '.google.com') {{
                $byName[$name] = $item
            }}
        }}
    }}

    # GGGateway DOM 探测：从活动页面提取真实邮箱 (WIZ_global_data.oPEP7c) 与 /u/ 序号
    $detectedEmail = ''
    $detectedAuthUser = ''
    if ($activePageUrl -match '/u/(\d+)(?:/|\?|$)') {{
        $detectedAuthUser = $Matches[1]
    }}
    if ($activePageWs) {{
        $jsExpr = '(() => {{ try {{ const re = /([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{{2,}})/; let em = ""; let au = ""; const mPath = location.pathname.match(/^\/u\/(\d+)(?:\/|$)/); if (mPath) au = mPath[1]; const d = window.WIZ_global_data; if (d) {{ if (typeof d.oPEP7c === "string") {{ const m = d.oPEP7c.match(re); if (m) em = m[1]; }} if (!au && d.QrtxK != null) au = String(d.QrtxK); }} if (!em) {{ const els = document.querySelectorAll("[data-email], button[aria-label*=\"@\"], a[aria-label*=\"@\"], [title*=\"@\"]"); for (const el of els) {{ const raw = el.getAttribute("data-email") || el.getAttribute("aria-label") || el.getAttribute("title") || ""; const m = raw.match(re); if (m) {{ em = m[1]; break; }} }} }} return JSON.stringify({{ email: em, auth_user: au }}); }} catch (e) {{ return "{{}}"; }} }})()'
        $evalParams = ConvertTo-Json -InputObject @{{ expression = $jsExpr; returnByValue = $true }} -Compress
        $evalRes = Invoke-CdpCommand $activePageWs 'Runtime.evaluate' $evalParams
        if ($evalRes -and $evalRes.result -and $evalRes.result.value) {{
            try {{
                $meta = ([string]$evalRes.result.value) | ConvertFrom-Json
                if ($meta.email) {{ $detectedEmail = [string]$meta.email }}
                if (-not $detectedAuthUser -and $meta.auth_user -match '^\d+$') {{ $detectedAuthUser = [string]$meta.auth_user }}
            }} catch {{}}
        }}
    }}

    $list = @()
    foreach ($k in $byKey.Keys) {{ $list += $byKey[$k] }}
    return @{{ list = $list; names = $byName; email = $detectedEmail; auth_user = $detectedAuthUser }}
}}

function Push-Cookies($snap) {{
    $list = $snap.list
    $names = $snap.names
    $hasPsid = $names.ContainsKey('__Secure-1PSID') -or $names.ContainsKey('__Secure-3PSID') -or $names.ContainsKey('SID')
    $hasSapi = $names.ContainsKey('SAPISID') -or $names.ContainsKey('__Secure-1PAPISID') -or $names.ContainsKey('__Secure-3PAPISID')
    $hasOsid = $names.ContainsKey('OSID') -or $names.ContainsKey('__Secure-OSID')
    $hasTs   = $names.ContainsKey('__Secure-1PSIDTS') -or $names.ContainsKey('__Secure-3PSIDTS') -or $names.ContainsKey('SIDCC')
    $emTag = if ($snap.email) {{ " | 邮箱:$($snap.email)" }} else {{ '' }}
    Write-Host "[3/3] 捕获凭据 $($list.Count) 条 (PSID:$hasPsid | SAPISID:$hasSapi | OSID:$hasOsid | TS:$hasTs$emTag)，正在同步至雲妈小锅饭网关..." -ForegroundColor Cyan

    $cookiesJson = ConvertTo-Json -InputObject $list -Depth 6 -Compress
    $bodyObj = @{{
        sync_token = $script:SyncToken
        name_prefix = $NamePrefix
        cookies = $cookiesJson
        email = [string]$snap.email
        auth_user = [string]$snap.auth_user
    }}
    $bodyBytes = [System.Text.Encoding]::UTF8.GetBytes(($bodyObj | ConvertTo-Json -Depth 4 -Compress))

    $lastErr = $null
    for ($attempt = 1; $attempt -le 3; $attempt++) {{
        try {{
            $resp = Invoke-RestMethod -Method Post -Uri "$GatewayUrl/__zy/admin/accounts/sync-by-token" -ContentType 'application/json; charset=utf-8' -Body $bodyBytes -TimeoutSec 45
            if ($resp -and $resp.next_sync_token) {{
                $script:SyncToken = [string]$resp.next_sync_token
            }}
            return $resp
        }} catch {{
            $lastErr = $_
            $code = 0
            try {{ $code = [int]$_.Exception.Response.StatusCode }} catch {{}}
            if ($code -eq 400 -or $code -eq 401 -or $attempt -ge 3) {{
                throw $lastErr
            }}
            Write-Host "      网络波动 (HTTP $code)，1.5 秒后自动第 $($attempt + 1) 次重试推送..." -ForegroundColor Yellow
            Start-Sleep -Milliseconds 1500
        }}
    }}
    throw $lastErr
}}

function Stop-SandboxBrowser($proc, [string]$dirPath) {{
    if ($proc) {{
        try {{
            if (-not $proc.HasExited) {{
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
                Start-Sleep -Milliseconds 600
            }}
        }} catch {{}}
    }}
    if ($dirPath -and (Test-Path -LiteralPath $dirPath)) {{
        for ($i = 0; $i -lt 5; $i++) {{
            try {{
                Remove-Item -LiteralPath $dirPath -Recurse -Force -ErrorAction Stop
                break
            }} catch {{
                Start-Sleep -Milliseconds 400
            }}
        }}
    }}
}}

$round = 1
$totalImported = 0

while ($true) {{
    $CdpPort = Get-FreeCdpPort
    $TempProfile = Join-Path $env:TEMP ("YunmaKitchen_Login_" + $PID + "_" + $round + "_" + (Get-Random -Minimum 1000 -Maximum 9999))
    New-Item -ItemType Directory -Force -Path $TempProfile | Out-Null

    Write-Host ''
    Write-Host "---------------- [第 $round 个账号抓号沙盒] ----------------" -ForegroundColor Cyan
    Write-Host "[1/3] 启动洁净临时浏览器 (端口 $CdpPort): $browser" -ForegroundColor Cyan
    $browserArgs = @(
        "--remote-debugging-port=$CdpPort",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        "--user-data-dir=`"$TempProfile`"",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-signin-scoped-device-id",
        "--enable-features=BoundSessionCredentialsKillSwitch",
        "--disable-features=DeviceBoundSessions,DeviceBoundSessionCredentials,BoundSessionCredentials,EnableBoundSessionCredentials,EnableBoundSessionCredentialsContinuity,EnableChromeRefreshTokenBinding,EnableChromeRefreshTokenBindingUpgrade,DeviceBoundSessionsForSingleSignOn,DeviceBoundSessionsFederatedRegistration,DeviceBoundSessionsForRestrictedSites,DeviceBoundSessionJsApi",
        "--user-agent=`"$Firefox152Ua`"",
        "about:blank"
    )
    $browserProc = Start-Process -PassThru -FilePath $browser -ArgumentList $browserArgs

    $ready = $false
    for ($i = 0; $i -lt 40; $i++) {{
        Start-Sleep -Milliseconds 400
        try {{
            $ver = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/version" -TimeoutSec 2
            if ($ver -and $ver.webSocketDebuggerUrl) {{
                $ready = $true
                break
            }}
        }} catch {{}}
    }}

    if (-not $ready) {{
        Stop-SandboxBrowser $browserProc $TempProfile
        Write-Host '[错误] 等待本地浏览器调试端口超时。' -ForegroundColor Red
        $retryAns = Read-Host '按回车重新开启新窗口重试（输入 q 退出）'
        if ($retryAns -eq 'q') {{ exit 1 }}
        continue
    }}

    # 在进入 Google 登录页前先通过 CDP 彻底关闭 DBSC 并抹除 Chrome Sec-CH-UA 品牌头，再导航至 AI Studio
    Disable-DbscOnPages $CdpPort
    try {{
        $initPages = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/list" -TimeoutSec 2
        foreach ($ip in $initPages) {{
            if ($ip.type -eq 'page' -and $ip.webSocketDebuggerUrl) {{
                Invoke-CdpCommand $ip.webSocketDebuggerUrl 'Page.navigate' '{{"url":"https://aistudio.google.com/prompts/new_chat?temporary=true&model=gemini-3.8-flash"}}' | Out-Null
                break
            }}
        }}
    }} catch {{}}

    Write-Host '[2/3] 请在弹出的浏览器中登录 Google 账号，直至进入 AI Studio 对话主界面...' -ForegroundColor Yellow
    Write-Host '      (全新空白沙盒互不串号，检测到完整凭据后自动入库并回收窗口)' -ForegroundColor Gray

    $windowClosedEarly = $false
    $deadline = (Get-Date).AddMinutes(30)
    while ((Get-Date) -lt $deadline) {{
        Start-Sleep -Milliseconds 1800
        if ($browserProc.HasExited) {{
            $windowClosedEarly = $true
            break
        }}
        try {{
            Disable-DbscOnPages $CdpPort
            $pages = Invoke-RestMethod -Uri "http://127.0.0.1:$CdpPort/json/list" -TimeoutSec 2
            $onLoggedInApp = $false
            foreach ($p in $pages) {{
                if ($p.type -eq 'page' -and $p.url -like 'https://aistudio.google.com/*' -and $p.url -notlike '*/welcome*' -and $p.url -notlike '*accounts.google.com*' -and $p.url -notlike '*/available-regions*') {{
                    $onLoggedInApp = $true
                    break
                }}
            }}
            if (-not $onLoggedInApp) {{ continue }}

            $snap = Collect-CleanGoogleCookies $CdpPort
            $names = $snap.names
            $hasPsid = $names.ContainsKey('__Secure-1PSID') -or $names.ContainsKey('__Secure-3PSID') -or $names.ContainsKey('SID')
            $hasSapi = $names.ContainsKey('SAPISID') -or $names.ContainsKey('__Secure-1PAPISID') -or $names.ContainsKey('__Secure-3PAPISID')
            $hasRot  = $names.ContainsKey('__Secure-1PSIDTS') -or $names.ContainsKey('__Secure-3PSIDTS') -or $names.ContainsKey('SIDCC') -or $names.ContainsKey('OSID') -or $names.ContainsKey('__Secure-OSID')
            if ($hasPsid -and $hasSapi -and $hasRot) {{
                Write-Host '      已检测到 AI Studio 主界面与登录凭据，等待 OSID 与旋转凭据落盘...' -ForegroundColor Green
                for ($w = 0; $w -lt 5; $w++) {{
                    Start-Sleep -Seconds 1
                    $checkSnap = Collect-CleanGoogleCookies $CdpPort
                    if ($checkSnap.names.ContainsKey('OSID') -or $checkSnap.names.ContainsKey('__Secure-OSID')) {{
                        break
                    }}
                }}
                Start-Sleep -Seconds 2
                break
            }}
        }} catch {{}}
    }}

    if ($windowClosedEarly) {{
        Stop-SandboxBrowser $browserProc $TempProfile
        Write-Host '[提示] 检测到登录浏览器在完成同步前被关闭。' -ForegroundColor Yellow
        $nextAns = Read-Host '按回车开启新窗口继续抓号，或输入 q 退出'
        if ($nextAns -eq 'q') {{ exit 0 }}
        continue
    }}

    $syncedThisRound = $false
    while (-not $syncedThisRound) {{
        try {{
            $snap = Collect-CleanGoogleCookies $CdpPort
            if ($snap.list.Count -eq 0) {{
                Write-Host '[提示] 尚未读到核心 Google Cookie，请确认浏览器已进入 AI Studio 对话页。' -ForegroundColor Yellow
            }} else {{
                $resp = Push-Cookies $snap
                $cnt = if ($resp -and $resp.imported_count) {{ [int]$resp.imported_count }} else {{ 1 }}
                $totalImported += $cnt
                Stop-SandboxBrowser $browserProc $TempProfile
                Write-Host ''
                Write-Host "[成功] 第 $round 轮入库完成！本次导入 $cnt 个账号（累计已导入 $totalImported 个）：" -ForegroundColor Green
                if ($resp -and $resp.accounts) {{
                    foreach ($acc in $resp.accounts) {{
                        Write-Host "   - $($acc.email) | ID: $($acc.id) | 订阅档位: $($acc.tier)" -ForegroundColor Green
                    }}
                }}
                $syncedThisRound = $true
                break
            }}
        }} catch {{
            Write-Host "[同步失败] $($_.Exception.Message)" -ForegroundColor Red
            if ($_.ErrorDetails -and $_.ErrorDetails.Message) {{
                Write-Host $_.ErrorDetails.Message -ForegroundColor Red
            }}
        }}
        $ans = Read-Host '请确认浏览器已进入 AI Studio 对话页（如有条款弹窗请点同意），按回车立即重试（输入 n 换新窗口，输入 q 退出）'
        if ($ans -eq 'q') {{
            Stop-SandboxBrowser $browserProc $TempProfile
            exit 1
        }}
        if ($ans -eq 'n') {{
            Stop-SandboxBrowser $browserProc $TempProfile
            break
        }}
    }}

    if ($syncedThisRound) {{
        Write-Host ''
        $cont = Read-Host '按【回车】立即开启新洁净窗口继续抓下一个 Google 账号（输入 q 完成并退出）'
        if ($cont -eq 'q') {{
            Write-Host "全部完成！本次共成功入库 $totalImported 个 Google 账号，回到管理后台即可查看。" -ForegroundColor Yellow
            exit 0
        }}
        $round++
    }}
}}
"""


def render_windows_bat(*, gateway_url: str, sync_token: str, name_prefix: str = "Google") -> str:
    """Wrap the PowerShell script into a double-clickable .bat file without hitting cmd.exe's 8191-char line limit.

    Embeds UTF-8 BOM PowerShell payload as 72-char `::B64:` comment lines and extracts to `%TEMP%` before launching,
    with an explicit `pause` guard on any non-zero exit so the terminal window never flash-closes silently.
    """
    ps1 = render_windows_ps1(
        gateway_url=gateway_url,
        sync_token=sync_token,
        name_prefix=name_prefix,
    )
    ps1_bytes = b"\xef\xbb\xbf" + ps1.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    b64 = base64.b64encode(ps1_bytes).decode("ascii")
    chunks = [f"::B64:{b64[i:i + 72]}" for i in range(0, len(b64), 72)]
    header = [
        "@echo off",
        "setlocal",
        "chcp 65001 >nul",
        "title Yunma-Kitchen AI Studio Local Login",
        'set "RND=%RANDOM%%RANDOM%"',
        'set "B64F=%TEMP%\\yunma_kitchen_login_%RND%.b64"',
        'set "PS1F=%TEMP%\\yunma_kitchen_login_%RND%.ps1"',
        'findstr /b "::B64:" "%~f0" > "%B64F%"',
        "if errorlevel 1 (",
        "  echo [ERROR] Failed to extract embedded script payload.",
        "  pause",
        "  exit /b 1",
        ")",
        'powershell -NoProfile -ExecutionPolicy Bypass -Command "$raw=(Get-Content -LiteralPath $env:B64F) -replace \'^::B64:\',\'\' -join \'\'; [IO.File]::WriteAllBytes($env:PS1F,[Convert]::FromBase64String($raw))"',
        'del /q "%B64F%" >nul 2>&1',
        'if not exist "%PS1F%" (',
        "  echo [ERROR] PowerShell failed to initialize temporary script.",
        "  pause",
        "  exit /b 1",
        ")",
        'powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1F%"',
        'set "EC=%ERRORLEVEL%"',
        'del /q "%PS1F%" >nul 2>&1',
        'if not "%EC%"=="0" (',
        "  echo.",
        "  echo [WARN] Script exited with code %EC%.",
        "  pause",
        ")",
        "exit /b %EC%",
    ]
    return "\r\n".join(header + chunks) + "\r\n"
