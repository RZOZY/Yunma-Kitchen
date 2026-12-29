# 雲猫小锅饭部署规格与验收清单

本文供部署代理使用。示例仅使用保留域名、回环地址和配置占位符。执行前从部署环境读取配置，验收记录中只保留状态码及脱敏结果。

## 1. 系统拓扑与端口分配

```text
Public    charity.example.org         /portal  /admin/zy  /v1*  /v1beta*
Peer      peer-a.charity.example.org  GET/POST /__zy/peer/*  (节点 A)
          peer-b.charity.example.org  GET/POST /__zy/peer/*  (节点 B)
Loopback  127.0.0.1:3001              SSH 本机回环
                     ↓
        gateway (127.0.0.1:3001) → aistudio-api (127.0.0.1:8080)
```

公网主域与双机专用同步隧道均回源到各自的网关并保留 Host。网关负责用户验证、密钥、配额、日志和双端页面。`aistudio-api` 是无头内部引擎，负责账号调度、模型调用和内部管理 API，不提供网页。原生单机部署与 Docker Compose（`mihomo` 作为共享网络命名空间宿主，各业务容器统一 `network_mode: "service:mihomo"`）均在 `127.0.0.1:7890/9090/8080/3001` 互通，宿主机仅绑定 `127.0.0.1` 的网关/引擎端口（不暴露 `7890`/`9090`），启动前核对 `.env` 密钥与回环绑定即可。若网关与引擎分处两台主机，按第 3 节配置私网连接，仅允许网关节点访问引擎。

## 2. 接口与凭据

| 调用方 | 目标 | 验收要点 |
|---|---|---|
| 用户浏览器 | 主域 `/portal` | 登录、饭票和个人额度均在用户门户处理 |
| 管理员浏览器 | `https://charity.example.org/portal` | Discord 登录后，从单点树菜单以 TOTP 或主域 Passkey（`rp_id="charity.example.org"`）完成 2FA，进入第四态同源 `/admin/zy` |
| 推理客户端 | 网关 `/v1/models`、`/v1/chat/completions` | 携带个人密钥，模型 ID 取自网关返回的 `pg-*` 目录 |
| 网关推理服务 | 引擎 `/v1/*`、`/v1beta/*` | `GATEWAY_UPSTREAM_API_KEY` 与引擎 `AISTUDIO_API_KEY` 一致，仅供推理 |
| 网关管理服务 | 引擎 `/auth/check`、`/stats`、`/rotation/*`、`/api/accounts*` 等 | `GATEWAY_UPSTREAM_ADMIN_PASSWORD` 对应 `AISTUDIO_WEB_PASSWORD`，仅供内部管理，设置专用推理密钥后禁止密码回退 |
| 网关内部转发 | 引擎身份签名校验 | 网关与引擎须配置相同的 `EGG_INTERNAL_RELAY_SECRET`，独立于管理密码与推理密钥，仅在服务端注入 |

### 2.1 模型与流式请求

从 `GET /v1/models` 的 `data[].id` 选取完整 ID，例如 `pg-gemini-4-carbon`。切换流式和非流式时保持模型 ID 不变，由请求体中的 `stream` 控制输出方式。发布模型列表时只展示当前可用目录，保留服务端对历史请求的兼容解析。

### 2.2 独立上游调度（可选）

- **持久化文件**：`data/independent_upstreams.json`
  ```json
  {
    "upstreams": [
      {
        "id": "moon",
        "name": "moon",
        "enabled": true,
        "base_url": "<UPSTREAM_BASE_URL>",
        "api_key": "<UPSTREAM_API_KEY>",
        "prefix": "moon-",
        "max_concurrency": 1
      }
    ]
  }
  ```
- **路由** `routes_openai.py` 的 `chat_completions` 先用 `split_model_alias(raw_model)` 解析别名，再由 `moon_upstream.match_upstream(real_model)` 在已启用的上游中按最长非空 `prefix` 匹配。命中后直接进入独立转发，跳过 `openai_to_gemini_request()`。
- **隔离** 客户端沿用网关目录中的模型 ID。引擎校验调用权限、去除路由前缀，按独立上游的代理配置转发。日志归属为 `upstream:{id}`，不计入本地 Cookie 账号。
- **并发** `moon_upstream.py` 按 `(event_loop, upstream_id)` 隔离 `asyncio.Semaphore`，上限由 `max_concurrency` 控制。流式请求从获取许可到流结束全程占用名额。正常结束、客户端断开或转发异常时，`finally` 调用 `_cleanup()` 释放信号量。
- **管理与观测** 由管理员在 `/admin/zy` 完成。引擎管理凭据只保存在服务端。

---

## 3. 分机部署可选的内网组网与端口转发（Windows 与云节点）

1. **Windows 侧安装并无界面常驻 Tailscale**：
   ```powershell
   winget install --id Tailscale.Tailscale -e --accept-package-agreements --accept-source-agreements
   & 'C:\Program Files\Tailscale\tailscale.exe' up --unattended
   ```
   > **避坑**：若不加 `--unattended`，Windows 无交互桌面会话时 `tailscaled` 会停在 `unexpected state: NoState`。

2. **用户态端口转发（`ts-forward-8080.py`，无需管理员权限）**：
   监听 `<HOME_TS_IP>:8080` 并双向异步转发至 `127.0.0.1:8080`，使 `aistudio-api` 继续只绑定本地回环端口。
   ```python
   import asyncio, os
   LISTEN_HOST = os.getenv("TS_FORWARD_HOST", "<HOME_TS_IP>")
   LISTEN_PORT = int(os.getenv("TS_FORWARD_PORT", "8080"))
   TARGET_HOST, TARGET_PORT = "127.0.0.1", 8080

   async def pipe(r, w):
       try:
           while chunk := await r.read(65536):
               w.write(chunk)
               await w.drain()
       except Exception:
           pass
       finally:
           w.close()

   async def handle(cr, cw):
       try:
           ur, uw = await asyncio.open_connection(TARGET_HOST, TARGET_PORT)
       except Exception:
           cw.close()
           return
       await asyncio.gather(pipe(cr, uw), pipe(ur, cw), return_exceptions=True)

   async def main():
       srv = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
       async with srv:
           await srv.serve_forever()

   asyncio.run(main())
   ```

3. **Windows 无窗口独立进程拉起模板（脱离宿主 Job Object）**：
   所有本地常驻进程（`aistudio-api`）均用 `Win32_Process.Create` + `ShowWindow = 0` + `pythonw.exe` 启动，避免 IDE/终端重启连带杀掉子进程，且桌面无黑框：
   ```powershell
   $si = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
   Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
       CommandLine = "`"$pyw`" `"<SCRIPT_PATH>`""
       CurrentDirectory = '<WORKDIR>'
       ProcessStartupInformation = $si
   }
   ```

---

## 4. InstaBox 云端部署规格（`/data/relay`）

> **InstaBox REST API 关键约束**：
> - 使用平台配置的 API 基址，鉴权头 `X-API-Key: <INSTABOX_API_KEY>`（变更操作带 `Idempotency-Key: <UUID>`）；
> - `POST /v1/machines/{id}/exec` 请求体为 `{"cmd": "..."}`，**单次 `cmd` 硬上限 `65536` 字节**——上传大文件（如数据库、打包代码）必须先 `base64` 后按 `<=55 KB` 分片 `printf '%s' >> /tmp/bundle.b64` 再解码；
> - 所有业务数据必须放在 `/data/relay/` 持久化目录。

### 4.1 安装基础环境与 Tailscale
```bash
mkdir -p /data/relay/{bin,gateway/cache,cloudflared,tailscale-state}
# 先安装 Tailscale，把 CLOUDFLARED_BINARY 设为已核验且匹配系统架构的二进制文件路径
install -m 0755 "$CLOUDFLARED_BINARY" /data/relay/bin/cloudflared
python3 -m venv /data/relay/.venv && /data/relay/.venv/bin/pip install -q -r /data/relay/requirements.txt

sudo mkdir -p /run/tailscale
sudo nohup tailscaled --state=/data/relay/tailscale-state/tailscaled.state --socket=/run/tailscale/tailscaled.sock >/data/relay/tailscale-state/tailscaled.log 2>&1 &
sleep 2
sudo tailscale up --hostname=instabox-relay
```

### 4.2 配置网关

下例为单机配置。分机部署时将下例的 `GATEWAY_UPSTREAM` 替换为引擎私网根地址（含协议和端口）。单独注入第 2 节的引擎凭据、网关管理密码和签名密钥。

```dotenv
GATEWAY_HOST=127.0.0.1
GATEWAY_PORT=3001
GATEWAY_UPSTREAM=http://127.0.0.1:8080
GATEWAY_ADMIN_HOST=
GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1
GATEWAY_DEFAULT_PRIMARY=node-primary
GATEWAY_PUBLIC_REQUIRE_PORTAL=1
PUBLIC_BASE_URL=https://charity.example.org
DISCORD_REDIRECT_URI=https://charity.example.org/auth/discord/callback
AUTO_QUICK_TUNNEL=0
```

V3.0 保持 `GATEWAY_ADMIN_HOST=` 留空，仅为可选双域回滚保留该项。`GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN` 默认 `1`。`GATEWAY_DEFAULT_PRIMARY` 用于双机热备默认主站声明（数据库已保存切主记录优先）。Discord、身份组、租约、UA 与摇号类环境变量仅作空库首次初始化引导默认值，落库后以 SQLite `system_settings` 后台已保存配置优先。

### 4.3 配置固定隧道

在 `/data/relay/cloudflared/config.yml` 中仅发布主域，拦截同步路径。双机为每个 Peer 另建独立隧道，按第 6 节限制方法和路径。以下示例假设隧道与网关运行在同一主机。

```yaml
tunnel: <TUNNEL_UUID>
credentials-file: /data/relay/cloudflared/<TUNNEL_UUID>.json
no-autoupdate: true
protocol: http2
edge-ip-version: "4"

ingress:
  - hostname: charity.example.org
    path: ^/__zy/peer/.*
    service: http_status:404
  - hostname: charity.example.org
    service: http://127.0.0.1:3001
  - service: http_status:404
```

## 5. Linux 服务启动与托管

**`scripts/linux/run_stack.sh` 仅适用于单机回环部署。** 脚本会启动本机引擎，并将 `GATEWAY_UPSTREAM` 覆盖为 `http://127.0.0.1:$AISTUDIO_PORT`，默认地址为 `http://127.0.0.1:8080`。

- **单机** 在项目根目录执行 `bash scripts/linux/run_stack.sh start`，再用 `bash scripts/linux/run_stack.sh status` 查看状态。开机启动参阅 `scripts/linux/install_systemd_units.sh`。
- **分机** 分别托管引擎与网关。按第 4.2 节设置私网 `GATEWAY_UPSTREAM`，单独启动网关进程，勿用 `run_stack.sh` 启动网关。

停机顺序在 `run_stack.sh`、systemd 与 Compose 下保持一致：先停公网隧道 `cloudflared`，网关先于引擎 `aistudio-api` 和对端同步隧道 `cloudflared_peer` 排空停机（Compose 中 `cloudflared_peer` 仅依赖 `mihomo` 而非 `gateway`，避免先停同步隧道打断排空期结算）。Uvicorn 排空 `55s`，结算收尾最多 `5s`；`run_stack.sh` 为网关留 `65s`，systemd 设 `TimeoutStopSec=75s`，Compose 设 `stop_grace_period: 75s`。六个 systemd 单元启用内存记账并核对 `MemoryHigh`。

单机安装与容器部署步骤见[部署与管理手册](DEPLOY_AND_ADMIN_GUIDE.md)。

## 6. 自动化验收检查清单

1. **健康检查** 在各自主机请求 `GET http://127.0.0.1:8080/health` 和 `GET http://127.0.0.1:3001/healthz`，均应返回 `HTTP 200`。检查引擎的 JSON 响应。分机部署时另从网关节点验证私网引擎的 `/health`。
2. **退役路径** 在对应主机带 `Accept: text/html` 逐项发送 `GET`，不跟随重定向。以下五处均须直接返回 `HTTP 404`。
   - 引擎 `http://127.0.0.1:8080/`、`http://127.0.0.1:8080/requests`、`http://127.0.0.1:8080/static/index.html`
   - 网关 `http://127.0.0.1:3001/upstream`、`http://127.0.0.1:3001/upstream/`
3. **主域与应急登录** 按第 2 节验证管理员解锁，确认 `last_2fa_protected` 只计 TOTP 与 `rp_id == parent` 的可用 Passkey。只剩 TOTP 和旧域或空 RP 凭证时，禁止关闭 TOTP。Discord 宕机仅用 `ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary`，在本机访问 `http://127.0.0.1:3001/__zy/admin/ssh-sso?t=<ticket>` 或 `http://127.0.0.1:3001/login`。
4. **引擎状态** 携带有效管理员会话请求 `GET /__gateway/upstream/status`，检查 `reachable` 是否为 `true`，并核对账号总数、可用账号数和鉴权结果。仅收到 `HTTP 200` 不能证明引擎可用。
5. **推理** 使用有额度的测试密钥请求网关 `GET /v1/models`。选择返回的 `pg-*` 模型，向 `POST /v1/chat/completions` 发送短消息，核对正文、调用记录和额度变化。启用独立上游时，另核对请求归属和 `max_concurrency` 限制。配置专用密钥后，使用引擎管理密码请求 `/v1` 或 `/v1beta` 必须鉴权失败。

### 6.1 路由前拒绝与响应头

最外层 ASGI 守卫仅放行三类 Host。下表的隐身拒绝在应用侧统一为 HTTP `404`，正文恰为 21B `{"error":"not found"}`，无 `Set-Cookie`。WebSocket 拒绝码为 `1008`。

| 入口 | 验收条件 |
|---|---|
| `Public` | `/portal` 可用，`/__zy/peer/*` 被阻断。匿名或普通成员请求 `/login`、`/admin`、`/admin/zy` 均为 `404`。缺少有效、未封禁管理员会话时，`/api/portal/admin/*` 在路由前隐身拒绝。`GET /auth/discord/logout` 返回 `404`，退出仅允许同源 `POST /auth/discord/logout` |
| `Peer` | 逐节点核验 Cloudflare 与应用双层均仅放行 `GET/POST /__zy/peer/*`，且须验证同步签名。其余方法和路径隐身拒绝 |
| `Loopback` 与非法 Host | 真正回环可登录。带伪造 `CF-*` 头的回环请求、未知 Host 和非回环裸 IP 均隐身拒绝 |

`yunma-kitchen-local-login.bat` 向主域 `POST /api/portal/account-sync`，通过 `X-Zy-Sync-Token` 传递 2h 可复用签名令牌。验证按 IP 限流、成功后自动换用 `next_sync_token`、缺失或无效时在读请求体前隐身拒绝。

核验 `X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`Permissions-Policy: camera=(), microphone=(), geolocation=()` 和 HTTPS 的 `Strict-Transport-Security`（HSTS）。HTML 还须有 `Cross-Origin-Opener-Policy: same-origin`（COOP）、每次响应独立的随机 Nonce CSP 及 `Cache-Control: no-store`。检查认证跳转 `302` 不缓存，SSE 逐块到达且无额外缓冲。

### 6.2 排空、退票与 30 天归档

- **停机** 按第 5 节核对预算。新 `/v1*`、`/v1beta*` 请求在预冻前返回 `503` 和 `Retry-After: 5`。在途请求在预占前登记，结算落库或进入 `pending_settlements` 后注销。
- **恢复** 优先补交持久化结算。本机排除仍在途和待结算租约。对端重启时，主站必须收到显式 `pending_lease_ids`，缺字段时继续等待。仅对确认中断且未结算的 `reserved` 租约转为 `released`，费用归零并自动退票。
- **历史补偿** 首次启动固定 `v302_orphan_refund_cutoff_ts`。仅处理水位内非管理员的 `orphaned_locked` 租约，`quota_lease_refunds` 按 `lease_id` 跨节点防重。同代有效授权原位恢复，过期、退回或跨代且成员、模型仍合格时，另发 `window_idx < 0` 的独立 24h 补偿票，不修改已有手工票或常规票。
- **归档 TTL** 先固化历史授权汇总，再推进 `shard_archive_cutoff_pt`。清理超过 30 天的合格分片及创建、更新时间均已过期且不待结算的 `committed`、`released` 租约。仅清理满期且满足同步确认条件的 `lottery_app`、`observed_ua` 临时墓碑。保留 `api_key_used` 终身计数、永久和未确认的墓碑。空分片或旧快照不得清零已归档汇总。
