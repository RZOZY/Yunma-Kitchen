# Yunma-Kitchen · 雲猫小锅饭

雲猫小锅饭是面向技术与创作社区的开源 Google AI Studio 共享网关，仅供非商业公益使用。

[用户门户](docs/USER_GUIDE.md)位于 `/portal`，用户在这里完成社区验证、领取饭票并查看额度。[管理控制台](docs/DEPLOY_AND_ADMIN_GUIDE.md)位于 `/admin/zy`，管理员在这里管理账号池、模型和配额。两个页面均由 `gateway` 提供，并统一采用全视口单点树状菜单与 14 页 42 面板等高 Panel Deck（支持跨设备云端布局偏好同步）。

客户端使用网关的 `/v1` 地址和个人密钥，从 `GET /v1/models` 返回的 `pg-*` 目录中选择模型。`aistudio-api` 是内部无头引擎，仅通过 API 为网关提供推理、账号调度和状态查询服务。站点同时在 `/terms`（服务条款）与 `/privacy`（隐私政策）提供公开非商业公益声明页。

---

## 社区准入与续期

Discord 登录使用 `identify` 和 `guilds.members.read` 核验成员资格，无需邀请机器人。网关加密保存刷新凭据，定期复核在群状态。

- **预设禁入**优先于身份组。名单绑定数字 Discord ID，改名无法绕过，永久生效，直至管理员移除。
- **四态身份组**中，`ranked` 按等级线准入，`whitelist` 免等级要求，`cosmetic` 仅展示，`blocked` 一票否决。
- **登录租约**为 `7` 天。回到 `/portal` 重新使用 Discord 登录即可续期。若租约已过期，验证通过后会签发新的个人 API 密钥，请同步更新客户端。个人信用记录和当日用量账本保留，重置密钥也不会清空账本。
- **客户端审计**针对 `/v1` 请求的 `User-Agent`，可选择观察、拒绝名单或允许名单模式。

## 配额日与四锅摇号

| 事项 | 时间与规则 |
| --- | --- |
| 配额重置 | 美国太平洋时间 `00:00`（`America/Los_Angeles`）。美国实行夏令时期间为北京时间 `15:00`，标准时期间为北京时间 `16:00` |
| 摇号报名 | 按北京时间（`Asia/Shanghai`）排窗，默认每日 `16:00`、`20:00`、`00:00`、`10:00` 开锅，不随美国夏令时调整 |
| 补充投放 | 管理员可临时加锅或直接发放饭票 |

在门户「博弈」查看各模型的报名热度、试算中签率和开奖结果。同等条件下，申请量越小，抽签权重越高。连续未中签、浪费和违规记录也会影响权重。

## 账号调度与流式请求

- 在 Windows 本机运行「账号蓄池」生成的 `yunma-kitchen-local-login.bat`，逐个登录授权账号。脚本向主域 `POST /api/portal/account-sync`，用 `X-Zy-Sync-Token` 传递可复用的 2h 签名令牌，每次成功后自动换用 `next_sync_token`。令牌缺失或无效时，网关在读请求体前返回不带 `Set-Cookie` 的 21B `404`。
- `quota_balanced` 按账号的模型余量分配请求。网关以 `GATEWAY_UPSTREAM_API_KEY` 对接引擎 `AISTUDIO_API_KEY`，仅供 `/v1`、`/v1beta` 推理。`AISTUDIO_WEB_PASSWORD` 仅供内部管理，配置专用推理密钥后禁止密码回退。
- 网关默认等待上游首响应 `60s`（`GATEWAY_GRACE`），进入流式转发后，空闲时每 `10s`（`GATEWAY_INTERVAL`）发送一次 SSE 心跳。环境变量以秒为单位，填写 `GATEWAY_GRACE=60` 和 `GATEWAY_INTERVAL=10`。
- 引擎用 `HTTP/2 PING` 维持上游连接。流式生成总期限默认 `600s`（`AISTUDIO_STREAM_TIMEOUT_SEC=600`），心跳不会延长这一期限。

## 网络、安全边界与热备

V3.0 模板默认 `PUBLIC_BASE_URL=`（留空，供本地或 Quick Tunnel 开箱启动；固定主域 Named Tunnel 生产部署时设为 `PUBLIC_BASE_URL=https://charity.example.org`）、`GATEWAY_ADMIN_HOST=`（留空）、`GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1`。公网仅发布主域，管理域配置只用于可选的双域回滚。

- **日常管理** 在 `/portal` 用 Discord 登录，从单点树菜单用 TOTP 或主域 Passkey（`rp_id="charity.example.org"`）完成 2FA，进入第四态同源 `/admin/zy`。`last_2fa_protected` 只统计 TOTP 和 `rp_id == parent` 的可用通行密钥，禁止删除最后一种。
- **Discord 故障** 仅用 SSH 回环转发 `ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary`，在本机打开 `http://127.0.0.1:3001/__zy/admin/ssh-sso?t=<ticket>` 或 `http://127.0.0.1:3001/login`。
- **Host 白名单** 最外层 ASGI 守卫只认 `Public`、`Peer`、`Loopback`。未知 Host、非回环裸 IP 和带伪造 `CF-*` 头的回环请求均返回 21B `404 {"error":"not found"}`，无 `Set-Cookie`，WebSocket 以 `1008` 关闭。Cloudflare 与应用层对 Peer 仅放行 `GET/POST /__zy/peer/*`。Public 封锁该路径，非管理员请求 `/api/portal/admin/*` 时在路由前返回同一隐身响应。退出仅支持同源 `POST /auth/discord/logout`，`GET /auth/discord/logout` 返回 `404`。
- **响应头** 不缓冲 SSE。全局设置 `X-Content-Type-Options: nosniff`、`Referrer-Policy` 和 `Permissions-Policy`，HTTPS 加 HSTS，HTML 加 COOP、逐响应随机 Nonce CSP 和 `Cache-Control: no-store`。
- **双机热备同步** 双机通过私有隧道同步账本、摇号状态、账号目录与墓碑。`PeerConfig` 源码默认同步间隔 `15s`（循环休眠 `min(10, max(3, interval))`），`.env.example` 推荐设为 `10s`；连续 `3` 次探活失败约 `30s` 触发热备接管。公网恢复还需等待隧道建连；若仅同步链路中断，先隔离异常节点再对账。

### 停机与账本恢复

网关用 `55s` 排空在途请求，再留最多 `5s` 收尾结算，`run_stack.sh` 等待 `65s`，systemd 设 `TimeoutStopSec=75s`。排空期间新 `/v1*`、`/v1beta*` 请求在预冻前收到 `503` 和 `Retry-After: 5`。

恢复时先核对 `pending_settlements` 和对端待结算清单，再自动释放中断且未结算的 `reserved` 租约并退票。截止水位内的历史 `orphaned_locked` 用户票按租约只退一次，优先恢复原票，符合补发条件时另发 24h 补偿票。终态数据按 30 天 TTL 归档清理，保留汇总、终身计数和未确认同步的墓碑。

---

## 目录结构速览

```text
Yunma-Kitchen/
├── gateway/                  # 公益门户、管理控制台、四锅摇号博弈、Discord 门禁、主备同步与 /v1 网关
│   ├── gateway.py            # FastAPI 入口，流式保活（GATEWAY_INTERVAL=10s，GATEWAY_GRACE=60s）
│   ├── _gw/                  # 网关入口会话、主域隐身门禁、配额令牌与上游转发子模块
│   └── zy/                   # 核心业务子包
│       ├── _db/              # SQLite 账本、摇号、布局偏好与管理员设置
│       ├── _routes/          # 门户与管理 API 路由（含摇号审计与批量成员操作）
│       ├── _auth/            # WebAuthn / TOTP 加密原语与 Discord 身份组提供者
│       ├── _peer/            # 主备签名文件同步与状态合并规则
│       ├── web/              # 模块化门户（portal/）、管理台（admin/）与共享组件（shared/）
│       └── csp.py            # 逐响应密码学随机 Nonce 严格 CSP 与 no-store 响应头
├── aistudio-api/             # 内部无头引擎，流式生成期限默认 600s，HTTP/2 PING 保活
├── scripts/linux/            # 免 Docker 原生 Linux 一键安装、5 秒级进程守护 watchdog 与热备份迁移脚本
├── docs/
│   ├── AGENT_BUILD_AND_OPS_GUIDE.md  # AI Agent 自动化建站与双机运维指南
│   ├── AI_DEPLOY_SPEC.md             # 部署规格、拓扑与自动化验收清单
│   ├── DEPLOY_AND_ADMIN_GUIDE.md     # 原生/Compose/分机部署与日常管理手册
│   ├── DEPLOYMENT_GUIDE_ZY.md        # 人工命令行/网页配置与跨机无损迁移实操手册
│   ├── PORTAL_AUTH_CONTRACT.md       # 门户会话、布局同步、身份核验与成员删档接口契约
│   └── USER_GUIDE.md                 # 社区成员门户使用与客户端接入指南
├── docker-compose.yml        # Docker Compose 共享回环编排模板（含可选 tunnel / peer profile）
└── .env.example              # 零敏感占位环境变量配置模板
```

---

## 两种快速建站方式

### 方式 A · 使用 AI Coding Agent

在本地打开仓库，让 Agent 按[建站与双机运维指南](docs/AGENT_BUILD_AND_OPS_GUIDE.md)操作。仅提供受限授权和密钥注入方式，切勿将密码、Cookie、订阅链接或隧道令牌粘贴进提示词。

### 方式 B · Linux VPS 原生单机部署

```bash
# 在已检出的仓库根目录执行
umask 077

# 1. 安装依赖和本机工具，首次安装时生成初始密码
bash scripts/linux/install_native.sh
chmod 600 .env
test -x bin/mihomo && test -x bin/cloudflared && test -x aistudio-api/.venv/bin/python

# 2. 按部署手册设置域名和独立密钥，核对 EGG_INTERNAL_RELAY_SECRET
#    生产环境设置 AUTO_QUICK_TUNNEL=0、GATEWAY_PUBLIC_REQUIRE_PORTAL=1 和 GATEWAY_ADMIN_HOST=（留空）
nano .env

# 3. 启动全栈服务与后台健康守护进程（含每日自动滚动热备份）
bash scripts/linux/run_stack.sh start
bash scripts/linux/run_stack.sh status
```

账号导入、主域接入与迁机见[人工部署手册](docs/DEPLOYMENT_GUIDE_ZY.md)。Compose 和分机部署见[部署与管理手册](docs/DEPLOY_AND_ADMIN_GUIDE.md)。

---

## 本地双端测试

在仓库根目录执行。网关使用已安装 `requirements.txt` 和 `pytest` 的 Python 环境，引擎使用 `uv` 和 `Python 3.11+`。以下各选一个测试文件。

```bash
python -m pytest -q gateway/zy/tests/test_v21_carbon_inflight_and_guard.py
(cd aistudio-api && uv run --extra test pytest -q tests/unit/test_stream_transport.py)
```

---

## 公益声明与开源致谢

1. 仅限非商业公益用途，禁止商业售卖、按量计费、代充转售或黑灰产用途。
2. 提交前用 `git status` 和 `git diff` 复核。禁止提交 `.env`、`data/`、`egg_relay.db`、`.portal_secret`、账号 Cookie 或代理订阅链接。
3. 上游协议签名与配额目录设计参考了 `GoldenglowMeow/GGGateway`，感谢社区贡献者。
