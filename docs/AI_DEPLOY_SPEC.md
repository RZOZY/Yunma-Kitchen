# 雲猫小锅饭部署规格与验收清单

本文供部署代理使用。域名、IP 和凭据均为占位符。执行前从部署环境读取配置，验收记录中只保留状态码及脱敏结果。

## 1. 系统拓扑与端口分配

```text
用户域名   /portal     /v1/*    /v1beta/* ──┐
管理域名   /login      /admin/zy          ──┴─ gateway (127.0.0.1:3001)
                                                │ 内部 API
                                                ▼
                                           aistudio-api (127.0.0.1:8080)
                                                │
                                                ▼
                                           Google AI Studio
```

两个域名的隧道均指向网关。网关负责用户验证、密钥、配额、日志和双端页面。`aistudio-api` 是无头内部引擎，负责账号调度、模型调用和内部管理 API，不提供网页。原生单机部署与 Docker Compose（`mihomo` 作为共享网络命名空间宿主，各业务容器统一 `network_mode: "service:mihomo"`）均在 `127.0.0.1:7890/9090/8080/3001` 互通，宿主机仅绑定 `127.0.0.1` 的网关/引擎端口（不暴露 `7890`/`9090`），启动前核对 `.env` 密钥与回环绑定即可。若网关与引擎分处两台主机，按第 3 节配置私网连接，仅允许网关节点访问引擎。

## 2. 接口与凭据

| 调用方 | 目标 | 验收要点 |
|---|---|---|
| 用户浏览器 | 用户域名 `/portal` | 登录、饭票和个人额度均在用户门户处理 |
| 管理员浏览器 | 管理域名 `/admin/zy`（应急）或主域 `/admin/zy`（第四态） | 可从管理域名独立登录，或在 `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1` 时从主域 `/portal` 经 2FA 解锁同源进入 |
| 推理客户端 | 网关 `/v1/models`、`/v1/chat/completions` | 携带个人密钥，模型 ID 取自网关返回的 `pg-*` 目录 |
| 网关推理服务 | 引擎 `/v1/*`、`/v1beta/*` | 使用 `GATEWAY_UPSTREAM_API_KEY`，与管理凭据分开配置 |
| 网关管理服务 | 引擎 `/auth/check`、`/stats`、`/rotation/*`、`/api/accounts*` 等 | `GATEWAY_UPSTREAM_ADMIN_PASSWORD` 与引擎的 `AISTUDIO_WEB_PASSWORD` 对应 |
| 网关内部转发 | 引擎身份签名校验 | 网关与引擎须配置相同的 `EGG_INTERNAL_RELAY_SECRET`，建议使用独立于管理密码的密钥，仅在服务端注入 |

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
        "base_url": "https://<UPSTREAM_HOST>",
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
> - 接口基址 `https://api.instabox.sh/v1`，鉴权头 `X-API-Key: <INSTABOX_API_KEY>`（变更操作带 `Idempotency-Key: <UUID>`）；
> - `POST /v1/machines/{id}/exec` 请求体为 `{"cmd": "..."}`，**单次 `cmd` 硬上限 `65536` 字节**——上传大文件（如数据库、打包代码）必须先 `base64` 后按 `<=55 KB` 分片 `printf '%s' >> /tmp/bundle.b64` 再解码；
> - 所有业务数据必须放在 `/data/relay/` 持久化目录。

### 4.1 安装基础环境与 Tailscale
```bash
mkdir -p /data/relay/{bin,gateway/cache,cloudflared,tailscale-state}
curl -fsSL https://tailscale.com/install.sh | sh
curl -fsSL -o /data/relay/bin/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x /data/relay/bin/cloudflared
python3 -m venv /data/relay/.venv && /data/relay/.venv/bin/pip install -q -r /data/relay/requirements.txt

sudo mkdir -p /run/tailscale
sudo nohup tailscaled --state=/data/relay/tailscale-state/tailscaled.state --socket=/run/tailscale/tailscaled.sock >/data/relay/tailscale-state/tailscaled.log 2>&1 &
sleep 2
sudo tailscale up --hostname=instabox-relay
```

### 4.2 配置网关

单机部署时将 `GATEWAY_UPSTREAM` 设为 `http://127.0.0.1:8080`。下例使用分机私网地址。替换占位符，并单独注入第 2 节的引擎凭据、网关管理密码和签名密钥。

```dotenv
GATEWAY_HOST=127.0.0.1
GATEWAY_PORT=3001
GATEWAY_UPSTREAM=http://<HOME_TS_IP>:8080
GATEWAY_ADMIN_HOST=admin.<YOUR_DOMAIN>
GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1
GATEWAY_DEFAULT_PRIMARY=node-primary
GATEWAY_PUBLIC_REQUIRE_PORTAL=1
PUBLIC_BASE_URL=https://<YOUR_DOMAIN>
DISCORD_REDIRECT_URI=https://<YOUR_DOMAIN>/auth/discord/callback
AUTO_QUICK_TUNNEL=0
```

> 说明：`GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN` 默认 `1`（设 `0` 可关闭主域同源第四态管理端）；`GATEWAY_DEFAULT_PRIMARY` 用于双机热备默认主站声明（数据库已保存切主记录优先）；Discord、身份组、租约、UA 与摇号类环境变量仅作空库首次初始化引导默认值，落库后以 SQLite `system_settings` 后台已保存配置优先。

### 4.3 配置固定隧道

在 `/data/relay/cloudflared/config.yml` 中分别指定用户域名和管理域名。以下示例假设隧道与网关运行在同一主机。

```yaml
tunnel: <TUNNEL_UUID>
credentials-file: /data/relay/cloudflared/<TUNNEL_UUID>.json
no-autoupdate: true
protocol: http2
edge-ip-version: "4"

ingress:
  - hostname: admin.<YOUR_DOMAIN>
    service: http://127.0.0.1:3001
  - hostname: <YOUR_DOMAIN>
    service: http://127.0.0.1:3001
  - service: http_status:404
```

## 5. Linux 服务启动与托管

**`scripts/linux/run_stack.sh` 仅适用于单机回环部署。** 脚本会启动本机引擎，并将 `GATEWAY_UPSTREAM` 覆盖为 `http://127.0.0.1:$AISTUDIO_PORT`，默认地址为 `http://127.0.0.1:8080`。

- **单机** 在项目根目录执行 `bash scripts/linux/run_stack.sh start`，再用 `bash scripts/linux/run_stack.sh status` 查看状态。开机启动参阅 `scripts/linux/install_systemd_units.sh`。
- **分机** 分别托管引擎与网关。按第 4.2 节设置私网 `GATEWAY_UPSTREAM`，单独启动网关进程，勿用 `run_stack.sh` 启动网关。

单机安装与容器部署步骤见[部署与管理手册](DEPLOY_AND_ADMIN_GUIDE.md)。

## 6. 自动化验收检查清单

1. **健康检查** 在各自主机请求 `GET http://127.0.0.1:8080/health` 和 `GET http://127.0.0.1:3001/healthz`，均应返回 `HTTP 200`。检查引擎的 JSON 响应。分机部署时另从网关节点验证私网引擎的 `/health`。
2. **退役路径** 在对应主机带 `Accept: text/html` 逐项发送 `GET`，不跟随重定向。以下五处均须直接返回 `HTTP 404`。
   - 引擎 `http://127.0.0.1:8080/`、`http://127.0.0.1:8080/requests`、`http://127.0.0.1:8080/static/index.html`
   - 网关 `http://127.0.0.1:3001/upstream`、`http://127.0.0.1:3001/upstream/`
3. **门户隔离** 用户域名的 `/portal` 应能打开。未登录或普通成员访问主域的 `/login`、`/admin`、`/admin/zy` 必须返回无特征隐身 `HTTP 404`。管理员可通过专用管理域名 `/login` 独立登录访问 `/admin/zy`，或在默认 `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1` 时从主域 `/portal` 完成 2FA 解锁同源进入 `/admin/zy`。
4. **引擎状态** 携带有效管理员会话请求 `GET /__gateway/upstream/status`，检查 `reachable` 是否为 `true`，并核对账号总数、可用账号数和鉴权结果。仅收到 `HTTP 200` 不能证明引擎可用。
5. **推理** 使用有额度的测试密钥请求网关 `GET /v1/models`。选择返回的 `pg-*` 模型，向 `POST /v1/chat/completions` 发送短消息，核对正文、调用记录和额度变化。启用独立上游时，另核对请求归属和 `max_concurrency` 限制。
