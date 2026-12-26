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

两个域名的隧道均指向网关。网关负责用户验证、密钥、配额、日志和双端页面。`aistudio-api` 是无头内部引擎，负责账号调度、模型调用和内部管理 API，不提供网页。单机部署优先使用回环地址。若网关与引擎分处两台主机，按第 3 节配置私网连接，仅允许网关节点访问引擎。

## 2. 接口与凭据

| 调用方 | 目标 | 验收要点 |
|---|---|---|
| 用户浏览器 | 用户域名 `/portal` | 登录、饭票和个人额度均在用户门户处理 |
| 管理员浏览器 | 管理域名 `/admin/zy` | 通过网关身份验证后管理站点、账号池和模型 |
| 推理客户端 | 网关 `/v1/models`、`/v1/chat/completions` | 携带个人密钥，模型 ID 取自网关返回的 `pg-*` 目录 |
| 网关推理服务 | 引擎 `/v1/*`、`/v1beta/*` | 使用 `GATEWAY_UPSTREAM_API_KEY`，与管理凭据分开配置 |
| 网关管理服务 | 引擎 `/auth/check`、`/stats`、`/rotation/*`、`/api/accounts*` 等 | `GATEWAY_UPSTREAM_ADMIN_PASSWORD` 与引擎的 `AISTUDIO_WEB_PASSWORD` 对应 |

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
- **路由与隔离约束**：
  1. 在 `chat_completions` 中解析 `real_model, mode = split_model_alias(raw_model)` 后、**执行 `Depends(get_client)` 与 `openai_to_gemini_request()` 之前**先匹配独立上游（按最长 `prefix` 匹配）。
  2. 命中独立上游后：
     - 调用 `request_log.set_request_account(f"upstream:{id}", f"{name}独立上游", tier=...)`，防止日志中间件回退显示本地 Cookie 账号名；
     - **禁止强制走 Google AI Studio 专用住宅代理（`settings.proxy_url`）**，避免第三方上游超时/降速；
     - 在引擎内完成模型别名与上游前缀解析，客户端始终使用网关目录中的模型 ID。
     - 使用按 `(event_loop, upstream_id)` 隔离的 `asyncio.Semaphore(max_concurrency)`：**流式请求必须在 `StreamingResponse` 生成器 `finally:` 中释放信号量**（不可在建连时释放）。
- **管理与观测** 由管理员在 `/admin/zy` 完成。引擎管理凭据只保存在服务端。

---

## 3. 分机部署可选的内网组网与端口转发（Windows ↔ 云节点）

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
GATEWAY_PUBLIC_REQUIRE_PORTAL=1
PUBLIC_BASE_URL=https://<YOUR_DOMAIN>
DISCORD_REDIRECT_URI=https://<YOUR_DOMAIN>/auth/discord/callback
AUTO_QUICK_TUNNEL=0
```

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

在项目根目录执行 `bash scripts/linux/run_stack.sh start`，随后执行 `bash scripts/linux/run_stack.sh status` 查看状态。需要开机启动时，参阅 `scripts/linux/install_systemd_units.sh`。单机安装与容器部署步骤见[部署与管理手册](DEPLOY_AND_ADMIN_GUIDE.md)。

## 6. 自动化验收检查清单

1. **引擎** 在引擎主机请求 `GET http://127.0.0.1:8080/health`，应返回 `200` 和 JSON。带 `Accept: text/html` 请求根路径、`/requests` 和 `/assets/app.js`，应返回 `404` 和 JSON。
2. **网关** 请求 `GET http://127.0.0.1:3001/healthz`，应返回 `200`。分机部署时另从网关节点验证私网引擎的 `/health`。
3. **门户隔离** 用户域名的 `/portal` 应能打开。未登录访问该域名的 `/login`、`/admin/zy` 应返回 `404`。通过管理域名登录后，应能访问 `/admin/zy`。
4. **引擎状态** 携带有效管理员会话请求 `GET /__gateway/upstream/status`，检查 `reachable` 是否为 `true`，并核对账号总数、可用账号数和鉴权结果。仅收到 HTTP `200` 不能证明引擎可用。
5. **推理** 使用有额度的测试密钥请求网关 `GET /v1/models`。选择返回的 `pg-*` 模型，向 `POST /v1/chat/completions` 发送短消息，核对正文、调用记录和额度变化。启用独立上游时，另核对请求归属和 `max_concurrency` 限制。
