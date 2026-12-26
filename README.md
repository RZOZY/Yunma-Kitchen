# Yunma-Kitchen · 雲猫小锅饭

> **面向社区的开源非商业 Google AI Studio 公益网关与 Agent 自动化建站底座**  
> *Open-Source Non-Commercial Community AI Studio Charity Gateway — Built for AI Coding Agents & Zero-Trust Operations*

---

## 项目简介

**Yunma-Kitchen（雲猫小锅饭）** 是一套专为技术与创作社区（如 SillyTavern / 酒馆角色扮演与开源 AI 社区）打造的**纯公益、非商业 AI Studio 共享网关系统**。

[用户门户](docs/USER_GUIDE.md)位于 `/portal`，用户在这里完成社区验证、领取饭票并查看额度。[管理控制台](docs/DEPLOY_AND_ADMIN_GUIDE.md)位于 `/admin/zy`，管理员在这里管理账号池、模型和配额。两个页面均由 `gateway` 提供。

客户端使用网关的 `/v1` 地址和个人密钥，从 `GET /v1/models` 返回的 `pg-*` 目录中选择模型。`aistudio-api` 是内部无头引擎，仅通过 API 为网关提供推理、账号调度和状态查询服务。

---

## 核心架构特性

### 1. 零 Bot 强门禁与反二道贩子风控
- **Discord OAuth2 社区在群核验（免拉 Bot）**：基于 `identify` + `guilds.members.read`，无需向目标社区服务器添加机器人，即可核验用户是否在群、是否通过入群筛查、是否持有必选身份组或处于禁言处罚期。
- **加密令牌周期复核与「饭票」机制**：OAuth 刷新凭据经服务端密钥加密存储，支持每 7 天一键续期饭票与后台静默在群复核；退群或违规自动吊销调用资格，续期或重置个人 `sk-egg-...` 密钥均不清空当日账本（一号一账本）。
- **`/v1` 客户端 UA 审计与风险黑名单**：内置针对 `One-API` / `New-API` / `VoAPI` / `Go-http-client` 等聚合转售程序的识别策略（观测 / 黑名单拦截 / 白名单模式），封禁名单按违规理由自动归档同步。

### 2. 四锅公平摇号与公开实时「博弈」竞技场
- **北京时间（BJT `Asia/Shanghai`）四锅分时投放**：默认每日 `16:00` 重置周期，按设定开窗时刻分锅投放号池安全余量，也可随时切换为「固定日额直扣」或「临时加锅」。
- **反贪婪加权抽签算法**：基于 Efraimidis-Spirakis 无放回加权抽样——申请额度越克制，中签权重越高（$(\text{minClaim}/q)^\alpha$）；内置**连黑保底倍率**与**空回/滥用惩罚衰减 + 申诉工单系统**。
- **实时公开「博弈」大厅**：报名窗口期内 2.5 秒实时推送各模型池竞争热度、400 轮蒙特卡洛中签率心电波形图、犹豫调额滑块试算，以及社区公开的**中签公告栏、欧皇榜与非酋榜**。

### 3. 本地洁净沙盒抓号器（`.bat`）与非破坏性号池调度
- **一次下载、2 小时无限连抓、零串号**：针对 1GB 低配 VPS 无法运行无头浏览器及机房 IP 易触发 Google 登录风控的问题，管理台一键生成零依赖 Windows `.bat` 抓号器——每轮在本机唤起全新临时空白浏览器沙盒（原生支持本机 Passkey / YubiKey），登录完成自动提取全套凭据与真实邮箱加密直传网关并回收临时目录，按回车即可继续连抓下一号。
- **非破坏性生命周期铁律（对齐 GGGateway）**：任何网络抖动、被动重定向或凭据过期**绝不自动硬删账号**；仅在权威 `SAPISIDHASH` MakerSuite RPC 与 `RotateCookies` 双重确认失效时标记 `需重新登录`，重登同邮箱即可原地无损复活。
- **按模型剩余比例均衡调度（`quota_balanced`）**：混放 `Free` / `Pro` / `Ultra` 多账号时，按各账号在 `pg-gemini-*` 各模型上的实时剩余次数与 Token 比例动态均衡分流，单模型 429 仅隔离该账号对应模型并毫秒级无感切号重试。

### 4. 内置本机 FlClash（Mihomo）分流与双 VPS 30 秒热备容灾
- **纯本机回环代理（`127.0.0.1:7890`）**：内置单文件 Mihomo 内核与可视化 FlClash 面板（实时网速波形、5 项核心 AI/Discord 服务连通性探测、全节点 2 秒并发测速、规则覆写），严格锁定 `allow-lan: false`，绝不向公网暴露代理端口。
- **Cloudflare Zero Trust 子域隔离**：主域名（如 `charity.example.org`）仅开放社区门户 `/portal` 与 `/v1`、`/v1beta` 推理接口，未登录访问 `/login`、`/admin/zy` 返回 `404`；管理后台独立绑定专用子域名（如 `admin.charity.example.org`），支持密码或已绑定 Discord 首步登录，配置后须通过 **WebAuthn 通行密钥（手机指纹 / FaceID / YubiKey）或 TOTP** 完成二步验证，已注册的 Passkey 也可直接一步登录。
- **主站固定承接 + 热备自动接管**：支持两台跨地域低配 VPS 通过独立私有隧道（`peer-a` / `peer-b`）双向增量同步 SQLite 账本、摇号状态与上游账号目录。日常公网流量锁定指定主站（零跨机抖动），热备节点静默驻车公网隧道并每 10 秒探活主站；连续 3 次失联后约 30 秒触发自动接管（实际公网恢复耗时取决于隧道建连；仅同步链路中断时需按运维手册先隔离再对账），主站恢复后 Make-Before-Break 平滑交回。

---

## 目录结构速览

```text
Yunma-Kitchen/
├── gateway/                  # 公益门户、管理控制台、四锅摇号博弈、Discord 门禁、主备同步与 /v1 网关
│   ├── gateway.py            # FastAPI 网关主入口（含 100s 防 Cloudflare 524 流式心跳保活）
│   └── zy/                   # 雲猫小锅饭核心业务层（SQLite 账本、液态玻璃双端 UI、FlClash、2FA、PeerSync）
├── aistudio-api/             # 内部无头引擎（WAA 签名守护、多号配额均衡矩阵）
├── scripts/linux/            # 免 Docker 原生 Linux 一键安装、5 秒级进程守护 watchdog 与热备份迁移脚本
├── docs/
│   ├── AGENT_BUILD_AND_OPS_GUIDE.md  # 【核心推荐】交给 AI Coding Agent 的全自动公益建站与双机运维指南
│   ├── DEPLOYMENT_GUIDE_ZY.md        # 人工命令行/网页配置与跨机无损迁移实操手册
│   └── PORTAL_AUTH_CONTRACT.md       # 门户门禁、身份核验与防贩子安全审计接口契约
├── docker-compose.yml        # Docker Compose 一键编排模板（含可选 tunnel / peer profile）
└── .env.example              # 零敏感占位环境变量配置模板
```

---

## 两种快速建站方式

### 方式 A：交给 AI Coding Agent 全自动建站（强烈推荐）

直接将本仓库克隆到本地，在 **Antigravity / Claude Code / Codex** 中打开项目目录，让 Agent 阅读 **[docs/AGENT_BUILD_AND_OPS_GUIDE.md](docs/AGENT_BUILD_AND_OPS_GUIDE.md)**。注意**仅向 Agent 提供受限授权与密钥注入方式，严禁将真实密码、Cookie、订阅链接或隧道令牌直接粘贴进提示词**；Agent 即可按标准安全基线为你完成从单机部署、子域隔离、2FA 加固到双机热备联调的全流程。

### 方式 B：Linux VPS 原生一键部署（免 Docker，1GB 内存即可流畅运行）

```bash
git clone https://github.com/RZOZY/Yunma-Kitchen.git /opt/Yunma-Kitchen
cd /opt/Yunma-Kitchen
umask 077

# 1. 构建 Python 虚拟环境、下载本机 Mihomo & cloudflared、初始化上游环境与随机安全密钥
bash scripts/linux/install_native.sh
chmod 600 .env
test -x bin/mihomo && test -x bin/cloudflared && test -x aistudio-api/.venv/bin/python

# 2. 生产环境编辑 .env：设置 AUTO_QUICK_TUNNEL=0、GATEWAY_PUBLIC_REQUIRE_PORTAL=1、
#    专用 GATEWAY_ADMIN_HOST，以及三把独立的 32 字节随机密钥（ADMIN / PORTAL / PEER）
nano .env

# 3. 启动全栈服务与后台健康守护进程（含每日自动滚动热备份）
bash scripts/linux/run_stack.sh start
bash scripts/linux/run_stack.sh status
```

详细分步配置（FlClash 订阅导入、本地 `.bat` 多号连抓、Cloudflare Zero Trust 主/管子域隔离、双节点主备同步）请查阅：
- **[Agent 自动化公益建站与双机容灾指南](docs/AGENT_BUILD_AND_OPS_GUIDE.md)**
- **[人工部署与无痛迁机实操手册](docs/DEPLOYMENT_GUIDE_ZY.md)**

---

## 本地运行测试

```bash
python -m pytest gateway/zy/tests gateway/test_token_logs.py -q
```

---

## 公益声明与开源致谢

1. **严格非商业公益用途**：本项目旨在帮助社区志愿者以公平、透明、防滥用的方式共享算力，**严禁将本项目用于任何商业售卖、按量计费、代充转售或黑灰产用途**。
2. **安全运维底线**：切勿将你自己的 `.env`、`data/`、`egg_relay.db`、`.portal_secret`、Google 账号 Cookie 或代理订阅链接提交至任何公开代码仓库（仓库 `.gitignore` 已默认忽略常见凭据与数据目录，但每次提交前仍须执行 `git status` 与 `git diff` 复核，严禁将敏感凭据写入受跟踪文件）。
3. **致谢**：上游协议签名与配额目录设计参考并致敬了优秀的开源项目 [GoldenglowMeow/GGGateway](https://github.com/GoldenglowMeow/GGGateway) 与社区前辈的探索成果。
