# 雲猫小锅饭部署与管理手册

## 一、确认入口和部署方式

| 用途 | 入口示例 | 使用者 |
|---|---|---|
| 用户门户 | `https://charity.example.org/portal` | 社区成员登录、领取饭票、获取密钥和查看额度 |
| 管理控制台 | `https://charity.example.org/admin/zy`（第四态） | 管理员配置站点、账号池、模型和配额 |
| 推理 API | `https://charity.example.org/v1` | 客户端使用个人密钥请求模型列表和对话 |
| 无头引擎 `aistudio-api` | `http://127.0.0.1:8080` | 仅供网关调用内部 API，不提供网页登录入口 |

两个页面均由 `gateway` 提供，默认监听 `127.0.0.1:3001`。原生单机与 Docker Compose（基于 `service:mihomo` 共享回环网络命名空间）均通过 `127.0.0.1` 访问本机 Mihomo（`:7890`/`:9090`）、引擎（`:8080`）与网关（`:3001`）；分机部署可通过 Tailscale 私网连接。公网隧道只转发到网关。

## 二、安装与启动

### 1. 获取源码

将 `REPOSITORY_URL` 设为已核验的仓库地址。

```bash
git clone "$REPOSITORY_URL" Yunma-Kitchen
cd Yunma-Kitchen
umask 077
```

### 2. 选择部署方式

**Linux VPS 原生单机部署**

```bash
bash scripts/linux/install_native.sh
chmod 600 .env
```

`scripts/linux/install_native.sh` 仅在缺少 `.env` 时生成初始配置，网关管理员密码、引擎管理密码、推理密钥三者独立。已有部署保留原数据和会话密钥，按下表拆分曾复用的凭据，核对后再启动。

```bash
bash scripts/linux/run_stack.sh start
bash scripts/linux/run_stack.sh status
```

开机启动及服务守护请参阅 `scripts/linux/install_systemd_units.sh`。容器或云实例重建前，先确认数据库、引擎账号数据及隧道配置已持久化。

**Docker Compose 部署**

首次部署且项目根目录没有 `.env` 时，复制 `.env.example` 并填写下表配置。

`docker-compose.yml` 以 `mihomo` 为共享网络命名空间宿主，`aistudio-api`、`gateway`、`cloudflared`、`cloudflared_peer` 均使用 `network_mode: "service:mihomo"`。容器间与原生单机部署同样统一通过 `127.0.0.1:7890/9090/8080/3001` 互通，无需修改 `GATEWAY_UPSTREAM=http://127.0.0.1:8080`。启动前请重点核对 `.env` 中的各项独立随机密钥，并确认宿主机端口映射（`AISTUDIO_BIND_HOST`、`GATEWAY_BIND_HOST`）仅绑定 `127.0.0.1`（`7890`/`9090` 不暴露至宿主机）。

```bash
docker compose up -d --build
docker compose ps
```

**分机部署**

**分机部署不能用 `scripts/linux/run_stack.sh` 启动网关。** 该脚本会拉起本地引擎，并强制覆盖 `GATEWAY_UPSTREAM` 为 `http://127.0.0.1:$AISTUDIO_PORT`（默认 `http://127.0.0.1:8080`）。仅修改 `.env` 中的上游地址无法切换到远端。

1. 在引擎主机运行 `aistudio-api`，将引擎端口转发到仅网关可访问的私网地址，见[部署规格第 3 节](AI_DEPLOY_SPEC.md)。
2. 从网关主机访问引擎私网端口 `8080` 的 `/health`，确认返回 JSON。在根目录 `.env` 中将 `GATEWAY_UPSTREAM` 设为引擎私网根地址，含协议和端口，勿附加 `/health` 或 `/v1`。
3. 核对两端密钥。在已安装网关依赖的仓库根目录单独启动网关，隧道和进程守护另行管理。

```bash
.venv/bin/python gateway/gateway.py
```

### 3. 配置网关和引擎

| 配置项 | 用途 | 配置建议 |
|---|---|---|
| `GATEWAY_HOST` / `GATEWAY_PORT` | 单独启动网关时的监听地址和端口 | 本机隧道使用 `127.0.0.1:3001`，Compose 宿主机绑定地址用 `GATEWAY_BIND_HOST`（默认 `127.0.0.1`） |
| `GATEWAY_UPSTREAM` | 引擎根地址 | 原生单机与 Compose 共享回环拓扑均使用 `http://127.0.0.1:8080`，分机部署填引擎私网地址 |
| `GATEWAY_UPSTREAM_API_KEY` | 网关调用引擎的推理密钥 | 将同一值注入引擎 `AISTUDIO_API_KEY`，仅用于 `/v1`、`/v1beta` |
| `GATEWAY_UPSTREAM_ADMIN_PASSWORD` | 引擎管理 API 鉴权 | 对应 `AISTUDIO_WEB_PASSWORD`，仅供内部管理。设置专用推理密钥后不再回退到该密码 |
| `EGG_INTERNAL_RELAY_SECRET` | 网关与引擎共享的内部转发密钥 | 单独生成，两端必须一致。分机部署需在两台主机分别注入，切勿下发给客户端 |
| `GATEWAY_ADMIN_PASSWORD` | 网关管理员登录密码 | 单独设置并妥善保存 |
| `GATEWAY_ADMIN_HOST` | 双域回滚选项 | V3.0 默认 `GATEWAY_ADMIN_HOST=`（留空），不发布公网管理子域 |
| `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN` | 主域第四态同源管理端开关 | 默认 `1`（允许已在主域 `/portal` 登录的管理员经 2FA 解锁同源进入 `/admin/zy`，未授权访问仍返回 `404`）；设 `0` 禁用 |
| `GATEWAY_DEFAULT_PRIMARY` | 双机热备默认主站节点 ID | 双机部署时两端填写一致（如 `node-primary`）；数据库已保存的切主记录优先 |
| `PUBLIC_BASE_URL` | 用户门户的站点根地址 | 例如 `https://charity.example.org` |
| `DISCORD_REDIRECT_URI` | 用户登录回调 | 例如 `https://charity.example.org/auth/discord/callback`，与 Discord 应用登记值保持一致 |
| `GATEWAY_PUBLIC_REQUIRE_PORTAL` | 公网入口访问限制 | 生产环境设为 `1` |
| `GATEWAY_TRUSTED_PROXIES` | 可提供客户端地址的代理 IP 或 CIDR | 仅填写实际受信任的代理 |
| `AUTO_QUICK_TUNNEL` | 启动时自动创建临时隧道 | 使用固定域名的生产环境设为 `0` |

> **配置优先级说明**：Discord 应用/身份组、登录租约、客户端 UA 过滤与四锅摇号相关环境变量仅作为**空库首次初始化引导默认值**；数据落库后一律以 SQLite `system_settings` 中后台已保存的配置优先。

分别配置管理员会话、用户门户和主备同步的独立随机密钥。安装、迁移和备份步骤见[人工部署手册](DEPLOYMENT_GUIDE_ZY.md)。

### 4. 接入 Cloudflare Tunnel

仅将 `charity.example.org` 经 HTTPS 隧道回源到 `http://127.0.0.1:3001`，保留原始 Host。双机另建两条同步隧道。最外层 ASGI 守卫只接受三类 Host。

- `Public` 拒绝 `/__zy/peer/*`。未登录、被封禁或普通成员访问 `/api/portal/admin/*` 时，在路由前隐身拒绝。匿名访问 `/login`、`/admin`、`/admin/zy` 也返回 `404`。退出仅允许同源 `POST /auth/discord/logout`，`GET /auth/discord/logout` 返回 `404`。
- `Peer`（`peer-a.charity.example.org`、`peer-b.charity.example.org`）在 Cloudflare 和应用层都只允许 `GET/POST /__zy/peer/*`。
- `Loopback` 仅限本机。回环请求伪造 `CF-*` 头、未知 Host、非回环裸 IP 及上述隐身拒绝均返回 21B `404 {"error":"not found"}`，不带 `Set-Cookie`，WebSocket 以 `1008` 关闭。

避免缓存动态页面或缓冲 SSE。核验 `X-Content-Type-Options: nosniff`、`Referrer-Policy`、`Permissions-Policy`、HTTPS 的 HSTS，以及 HTML 的 COOP、逐响应随机 Nonce CSP 与 `Cache-Control: no-store`。

## 三、首次配置与日常管理

**首次配置与 Discord 故障应急** 仅通过 SSH 回环转发。在本机运行 `ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary`（替换 SSH 别名），访问 `http://127.0.0.1:3001/login` 或 `http://127.0.0.1:3001/__zy/admin/ssh-sso?t=<ticket>`。首次配置 Discord 应用、社区及身份组，绑定管理员身份，启用 TOTP。验证主域登录后关闭转发。

1. **日常登录** 打开 `https://charity.example.org/portal`，用 Discord 登录，在单点树菜单用 TOTP 或主域 Passkey（`rp_id="charity.example.org"`）完成 2FA，进入第四态同源 `/admin/zy`。在主域注册并测试 Passkey。`last_2fa_protected` 只计可用 TOTP 与 `rp_id == parent` 的 Passkey，旧域和空 RP 凭证不能用于关闭最后一种可用因素。
2. **账号蓄池** 在本机运行 `yunma-kitchen-local-login.bat`，登录后核对账号状态。脚本直连主域 `POST /api/portal/account-sync`，通过 `X-Zy-Sync-Token` 发送 2h 可复用签名令牌，成功后自动换用 `next_sync_token`。令牌缺失或无效时，在读请求体前返回无 Cookie 的 21B `404`。
3. **模型与配额** 核对启用的模型和账号可用容量，设置分配规则及北京时间摇号窗口。配额日按美国太平洋时间零点重置。可用模型以 `GET /v1/models` 返回值为准，例如 `pg-gemini-4-carbon`。
4. **密钥与日志** 核对用户饭票、密钥状态、搜索权限和模型剩余额度。排查失败请求时，按时间、模型与错误码查找记录。向用户提供[接入指南](USER_GUIDE.md)，只分享用户域名和 API 地址。
5. **健康检查** 先检查网关 `/healthz`，再用管理员会话查询 `/__gateway/upstream/status`。若 `reachable` 为 `false`，检查引擎进程和私网连接。若 `auth_ok` 为 `false`，核对引擎管理密码。引擎可达但无法推理时，再检查推理密钥、账号池状态及模型配额。

## 四、停机、退票与归档

- 停机顺序在 `run_stack.sh`、systemd 与 Compose 下保持一致：先停公网隧道 `cloudflared`，在网关排空期间保持引擎 `aistudio-api` 与对端同步隧道 `cloudflared_peer` 在线，避免中断排空期跨机 `settle-lease` 结算。排空期间新 `/v1*`、`/v1beta*` 请求在预冻前返回 `503` 和 `Retry-After: 5`。网关预算为 `55s` 排空加最多 `5s` 结算，`run_stack.sh` 等待 `65s`，systemd 设置 `TimeoutStopSec=75s`，Compose 设置 `stop_grace_period: 75s`。
- 停机与重启先核对 `pending_settlements`，优先补交结算。对端重启后须收到显式 `pending_lease_ids`，才可排除待结算项并释放中断未结算的 `reserved` 预冻，自动退票。
- 首次迁移固定截止水位。历史 `orphaned_locked` 用户租约按 `lease_id` 幂等退还，原票同代有效时原位恢复，过期、退回或跨代且仍符合资格时另发独立 24h 补偿票。
- 30 天 TTL 清理前先保存授权汇总。只清理符合条件的终态租约、旧用量分片和已确认的临时墓碑，保留待结算记录、`api_key_used` 终身计数和永久墓碑。
