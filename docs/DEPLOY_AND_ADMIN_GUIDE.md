# 雲猫小锅饭部署与管理手册

## 一、确认入口和部署方式

| 用途 | 入口示例 | 使用者 |
|---|---|---|
| 用户门户 | `https://charity.example.org/portal` | 社区成员登录、领取饭票、获取密钥和查看额度 |
| 管理控制台 | `https://admin.charity.example.org/admin/zy`（应急） / `https://charity.example.org/admin/zy`（第四态） | 管理员配置站点、账号池、模型和配额 |
| 推理 API | `https://charity.example.org/v1` | 客户端使用个人密钥请求模型列表和对话 |
| 无头引擎 `aistudio-api` | `http://127.0.0.1:8080` | 仅供网关调用内部 API，不提供网页登录入口 |

两个页面均由 `gateway` 提供，默认监听 `127.0.0.1:3001`。原生单机与 Docker Compose（基于 `service:mihomo` 共享回环网络命名空间）均通过 `127.0.0.1` 访问本机 Mihomo（`:7890`/`:9090`）、引擎（`:8080`）与网关（`:3001`）；分机部署可通过 Tailscale 私网连接。公网隧道只转发到网关。

## 二、安装与启动

### 1. 获取源码

```bash
git clone https://github.com/RZOZY/Yunma-Kitchen.git
cd Yunma-Kitchen
umask 077
```

### 2. 选择部署方式

**Linux VPS 原生单机部署**

```bash
bash scripts/linux/install_native.sh
chmod 600 .env
```

`scripts/linux/install_native.sh` 仅在缺少 `.env` 时生成初始配置。它单独生成 `GATEWAY_ADMIN_PASSWORD`，并将同一个随机值写入 `AISTUDIO_WEB_PASSWORD` 和 `GATEWAY_UPSTREAM_API_KEY`。生产上线前按下表核对并分离管理密码、推理密钥和内部转发密钥。已有部署请保留原配置和数据目录。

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
2. 在网关主机确认 `http://<引擎私网地址>:8080/health` 返回 JSON。在根目录 `.env` 设置 `GATEWAY_UPSTREAM=http://<引擎私网地址>:8080`，替换占位地址，勿附加 `/health` 或 `/v1`。
3. 核对两端密钥。在已安装网关依赖的仓库根目录单独启动网关，隧道和进程守护另行管理。

```bash
.venv/bin/python gateway/gateway.py
```

### 3. 配置网关和引擎

| 配置项 | 用途 | 配置建议 |
|---|---|---|
| `GATEWAY_HOST` / `GATEWAY_PORT` | 单独启动网关时的监听地址和端口 | 本机隧道使用 `127.0.0.1:3001`，Compose 宿主机绑定地址用 `GATEWAY_BIND_HOST`（默认 `127.0.0.1`） |
| `GATEWAY_UPSTREAM` | 引擎根地址 | 原生单机与 Compose 共享回环拓扑均使用 `http://127.0.0.1:8080`，分机部署填引擎私网地址 |
| `GATEWAY_UPSTREAM_API_KEY` | 网关调用引擎的推理密钥 | 先在引擎 `config.yaml` 的 `api_keys` 中配置专用推理密钥，再将同一值注入网关 |
| `GATEWAY_UPSTREAM_ADMIN_PASSWORD` | 引擎管理 API 鉴权 | 对应引擎的 `AISTUDIO_WEB_PASSWORD`，与推理密钥分开配置 |
| `EGG_INTERNAL_RELAY_SECRET` | 网关与引擎共享的内部转发密钥 | 单独生成，两端必须一致。分机部署需在两台主机分别注入，切勿下发给客户端 |
| `GATEWAY_ADMIN_PASSWORD` | 网关管理员登录密码 | 单独设置并妥善保存 |
| `GATEWAY_ADMIN_HOST` | 专用应急管理域名 | 例如 `admin.charity.example.org`，仅填写主机名 |
| `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN` | 主域第四态同源管理端开关 | 默认 `1`（允许已在主域 `/portal` 登录的管理员经 2FA 解锁同源进入 `/admin/zy`，未授权访问仍返回 `404`）；设 `0` 禁用 |
| `GATEWAY_DEFAULT_PRIMARY` | 双机热备默认主站节点 ID | 双机部署时两端填写一致（如 `node-primary`）；数据库已保存的切主记录优先 |
| `PUBLIC_BASE_URL` | 用户门户的站点根地址 | 例如 `https://charity.example.org` |
| `DISCORD_REDIRECT_URI` | 用户登录回调 | 例如 `https://charity.example.org/auth/discord/callback`，与 Discord 应用登记值保持一致 |
| `GATEWAY_PUBLIC_REQUIRE_PORTAL` | 公网入口访问限制 | 生产环境设为 `1` |
| `GATEWAY_TRUSTED_PROXIES` | 可提供客户端地址的代理 IP 或 CIDR | 仅填写实际受信任的代理 |
| `AUTO_QUICK_TUNNEL` | 启动时自动创建临时隧道 | 使用固定域名的生产环境设为 `0` |
| `GATEWAY_ADMIN_PORTAL_TOKEN` | 临时隧道的私密登录路径令牌 | 仅管理员持有 |

> **配置优先级说明**：Discord 应用/身份组、登录租约、客户端 UA 过滤与四锅摇号相关环境变量仅作为**空库首次初始化引导默认值**；数据落库后一律以 SQLite `system_settings` 中后台已保存的配置优先。

分别配置管理员会话、用户门户和主备同步的独立随机密钥。安装、迁移和备份步骤见[人工部署手册](DEPLOYMENT_GUIDE_ZY.md)。

### 4. 接入 Cloudflare Tunnel

- **固定域名** 将用户域名和管理域名都指向 `http://127.0.0.1:3001`。未登录或普通成员访问主域 `/login`、`/admin`、`/admin/zy` 必须返回隐身 `HTTP 404`。管理员可通过专用管理域 `/login` 独立应急登录，或在默认 `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1` 时从主域 `/portal` 的单点树菜单完成 2FA 解锁同源进入 `/admin/zy`。
- **临时隧道** 在未绑定专用管理域名且启用了临时入口时，用户访问当前有效域名的 `/portal`。管理员通过 `/portal-<令牌>` 登录，再进入 `/admin/zy`。临时域名变化后，用户需要更新客户端 `Base URL`。请勿向用户分发管理路径或令牌。
- **本机调试** 可通过本机回环地址或 SSH 端口转发访问网关。引擎健康检查使用 `/health`，无须开放引擎端口。

## 三、首次配置与日常管理

1. **管理员登录** 在 `/admin/zy` 检查站点配置和身份验证方式，按需绑定通行密钥或 TOTP。配置 Discord 应用、社区及身份组要求后，用普通成员账号验证 `/portal` 登录流程。
2. **账号蓄池** 在管理员自己的电脑上运行控制台生成的 `.bat`，完成浏览器登录后回到管理台核对邮箱、账号等级和可用状态。凭据过期时为对应账号重新登录。
3. **模型与配额** 核对启用的模型和账号可用容量，设置分配规则及北京时间摇号窗口。配额日按美国太平洋时间零点重置。可用模型以 `GET /v1/models` 返回值为准，例如 `pg-gemini-4-carbon`。
4. **密钥与日志** 核对用户饭票、密钥状态、搜索权限和模型剩余额度。排查失败请求时，按时间、模型与错误码查找记录。向用户提供[接入指南](USER_GUIDE.md)，只分享用户域名和 API 地址。
5. **健康检查** 先检查网关 `/healthz`，再用管理员会话查询 `/__gateway/upstream/status`。若 `reachable` 为 `false`，检查引擎进程和私网连接。若 `auth_ok` 为 `false`，核对引擎管理密码。引擎可达但无法推理时，再检查推理密钥、账号池状态及模型配额。
