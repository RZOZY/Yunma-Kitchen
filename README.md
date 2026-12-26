# Yunma-Kitchen · 雲猫小锅饭

雲猫小锅饭是面向技术与创作社区的开源 Google AI Studio 共享网关，仅供非商业公益使用。

[用户门户](docs/USER_GUIDE.md)位于 `/portal`，用户在这里完成社区验证、领取饭票并查看额度。[管理控制台](docs/DEPLOY_AND_ADMIN_GUIDE.md)位于 `/admin/zy`，管理员在这里管理账号池、模型和配额。两个页面均由 `gateway` 提供。

客户端使用网关的 `/v1` 地址和个人密钥，从 `GET /v1/models` 返回的 `pg-*` 目录中选择模型。`aistudio-api` 是内部无头引擎，仅通过 API 为网关提供推理、账号调度和状态查询服务。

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

- 在 Windows 本机运行「账号蓄池」生成的 `.bat`，用临时浏览器逐个登录授权账号。凭据失效时可用同一邮箱重新登录。`quota_balanced` 按各账号的模型余量分配请求。
- 网关默认等待上游首响应 `60s`（`GATEWAY_GRACE`），进入流式转发后，空闲时每 `10s`（`GATEWAY_INTERVAL`）发送一次 SSE 心跳。环境变量以秒为单位，填写 `GATEWAY_GRACE=60` 和 `GATEWAY_INTERVAL=10`。
- 引擎用 `HTTP/2 PING` 维持上游连接。流式生成总期限默认 `600s`（`AISTUDIO_STREAM_TIMEOUT_SEC=600`），心跳不会延长这一期限。

## 网络与热备

「FLClash」管理本机 Mihomo 出口（`127.0.0.1:7890`）。通过 Cloudflare Tunnel 将成员域名和管理域名分开，管理员可绑定 Passkey 或 TOTP。

双机通过私有隧道同步账本、摇号状态和账号目录。备机按 `10s` 间隔探活时，连续 `3` 次失败约 `30s` 后触发接管。公网恢复还需等待隧道建连。若只有同步链路中断，先隔离异常节点再对账。

---

## 目录结构速览

```text
Yunma-Kitchen/
├── gateway/                  # 公益门户、管理控制台、四锅摇号博弈、Discord 门禁、主备同步与 /v1 网关
│   ├── gateway.py            # FastAPI 入口，流式保活（GATEWAY_INTERVAL=10s，GATEWAY_GRACE=60s）
│   └── zy/                   # SQLite 账本、门户与管理界面、FLClash、2FA、主备同步
├── aistudio-api/             # 内部无头引擎，流式生成期限默认 600s，HTTP/2 PING 保活
├── scripts/linux/            # 免 Docker 原生 Linux 一键安装、5 秒级进程守护 watchdog 与热备份迁移脚本
├── docs/
│   ├── AGENT_BUILD_AND_OPS_GUIDE.md  # Agent 建站与双机运维指南
│   ├── DEPLOYMENT_GUIDE_ZY.md        # 人工命令行/网页配置与跨机无损迁移实操手册
│   └── PORTAL_AUTH_CONTRACT.md       # 门户门禁、身份核验与防贩子安全审计接口契约
├── docker-compose.yml        # Docker Compose 一键编排模板（含可选 tunnel / peer profile）
└── .env.example              # 零敏感占位环境变量配置模板
```

---

## 两种快速建站方式

### 方式 A · 使用 AI Coding Agent

在本地打开仓库，让 Agent 按[建站与双机运维指南](docs/AGENT_BUILD_AND_OPS_GUIDE.md)操作。仅提供受限授权和密钥注入方式，切勿将密码、Cookie、订阅链接或隧道令牌粘贴进提示词。

### 方式 B · Linux VPS 原生单机部署

```bash
git clone https://github.com/RZOZY/Yunma-Kitchen.git /opt/Yunma-Kitchen
cd /opt/Yunma-Kitchen
umask 077

# 1. 安装依赖和本机工具，首次安装时生成初始密码
bash scripts/linux/install_native.sh
chmod 600 .env
test -x bin/mihomo && test -x bin/cloudflared && test -x aistudio-api/.venv/bin/python

# 2. 按部署手册设置域名和独立密钥，核对 EGG_INTERNAL_RELAY_SECRET
#    生产环境设置 AUTO_QUICK_TUNNEL=0、GATEWAY_PUBLIC_REQUIRE_PORTAL=1 和 GATEWAY_ADMIN_HOST
nano .env

# 3. 启动全栈服务与后台健康守护进程（含每日自动滚动热备份）
bash scripts/linux/run_stack.sh start
bash scripts/linux/run_stack.sh status
```

账号导入、域名隔离与迁机见[人工部署手册](docs/DEPLOYMENT_GUIDE_ZY.md)。Compose 和分机部署见[部署与管理手册](docs/DEPLOY_AND_ADMIN_GUIDE.md)。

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
3. 上游协议签名与配额目录设计参考了 [GoldenglowMeow/GGGateway](https://github.com/GoldenglowMeow/GGGateway)，感谢社区贡献者。
