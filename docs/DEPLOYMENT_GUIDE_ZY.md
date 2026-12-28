# Yunma-Kitchen（雲猫小锅饭）人工部署与无损迁机手册

适用于 Ubuntu / Debian 原生部署。新站按第 1～5 节操作，双机继续第 6 节，已有站点迁机先读第 7 节。需要 Agent 协作时使用[自动化建站与双机容灾指南](AGENT_BUILD_AND_OPS_GUIDE.md)。

## 1. 安装并保留恢复入口

准备一台至少 `1 GB` 内存的 `amd64` 或 `arm64` 主机、可用的私网 SSH 和带外控制台。以下假设仓库已放在 `/opt/Yunma-Kitchen`，由同一服务用户管理。先确认目录中没有待迁移的旧库。以有权限的账号安装系统依赖，再以服务用户执行项目脚本。

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip curl gzip tar
cd /opt/Yunma-Kitchen
umask 077
bash scripts/linux/install_native.sh
chmod 600 .env
test -x bin/mihomo && test -x bin/cloudflared && test -x aistudio-api/.venv/bin/python
```

检查安装输出中的上游依赖与签名服务警告。首次安装会在缺少 `.env` 时生成密码和入口配置。请通过受保护的编辑器保存到密码管理器，避免把整份配置打印到终端。启动器会用 Bash 读取 `.env`，仅允许可信用户写入，含特殊字符的值需正确引用。

## 2. 设置域名与登录

在现有 `.env` 中逐项修改，保留安装器生成的密码。示例域名须替换为自有域名。先保持公网隧道令牌为空，完成本机检查后再接入。

```dotenv
GATEWAY_BIND_HOST=127.0.0.1
GATEWAY_PORT=3001
AISTUDIO_BIND_HOST=127.0.0.1
AISTUDIO_PORT=8080
GATEWAY_UPSTREAM=http://127.0.0.1:8080
AISTUDIO_PROXY=http://127.0.0.1:7890
MIHOMO_API_URL=http://127.0.0.1:9090
PUBLIC_BASE_URL=https://charity.example.org
GATEWAY_ADMIN_HOST=admin.charity.example.org
GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1
GATEWAY_PUBLIC_REQUIRE_PORTAL=1
AUTO_QUICK_TUNNEL=0
GATEWAY_QUICK_ALLOW_ADMIN=0
DISCORD_REDIRECT_URI=https://charity.example.org/auth/discord/callback
UA_FILTER_MODE=audit
```

- 新站用密码管理器生成三份独立的 `32` 字节随机值，分别保存为 `GATEWAY_ADMIN_SECRET`、`GATEWAY_PORTAL_SECRET`、`GATEWAY_PEER_SECRET`。单机留空 `GATEWAY_PEER_URL`。迁机沿用原密钥。
- 按[部署与管理手册](DEPLOY_AND_ADMIN_GUIDE.md)核对引擎管理密码和推理密钥，另设网关与引擎共享的 `EGG_INTERNAL_RELAY_SECRET`。
- 在 Discord 应用中登记以下两个完整回调。填写 `DISCORD_CLIENT_ID`、`DISCORD_CLIENT_SECRET`、`DISCORD_ALLOWED_GUILD_IDS` 和 `DISCORD_GUILD_NAME`。多个 Guild ID 用逗号分隔。按社区规则填写 `DISCORD_REQUIRED_ROLE_IDS` 与 `DISCORD_BLOCKED_ROLE_IDS`。
  - 成员登录用 `https://charity.example.org/auth/discord/callback`，授权范围为 `identify guilds.members.read`。
  - 管理员登录用 `https://admin.charity.example.org/auth/discord/admin-callback`，授权范围为 `identify`。

## 3. 启动、接入隧道与验收

```bash
bash scripts/linux/run_stack.sh start
bash scripts/linux/run_stack.sh status
curl -fsS -o /dev/null http://127.0.0.1:3001/api/portal/gate
curl -fsS -o /dev/null http://127.0.0.1:8080/health
ss -lnt
```

核对网关、上游及 Mihomo 的 `7890` 和 `9090` 均只监听回环。需要本地管理时，在自己的电脑上通过已配置的 SSH 别名执行 `ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary`，打开 `http://127.0.0.1:3001/login`。确认恢复入口可用后再限制公网入站。

在 Cloudflare 创建一条公网 Named Tunnel。以下两条路由都保留原始 Host，启用 HTTPS，禁止对公网发布同步路径 `/__zy/peer/*`。

| 主机名 | 回源 | 用途 |
| --- | --- | --- |
| `charity.example.org` | `http://127.0.0.1:3001` | 成员门户与模型请求 |
| `admin.charity.example.org` | `http://127.0.0.1:3001` | 管理员登录与后台 |

将该隧道连接器令牌私下写入 `CLOUDFLARE_TUNNEL_TOKEN`。对 `/login`、`/admin` 及子路径、`/auth/*`、`/__zy/*`、`/__gateway/*`、`/api/*`、`/v1/*` 设置缓存绕过。执行 `bash scripts/linux/run_stack.sh restart`。单机公网隧道指标监听 `127.0.0.1:20241`。

先限制管理域访问来源，在管理域 `admin.charity.example.org` 登录「中心 ▸ 安全」，修改强密码、绑定本人 Discord、注册父域 Passkey（手机或 YubiKey）并验证 TOTP。专用管理域保留为独立应急登录入口，同时兼容父域与旧管理域双 RP Passkey 回退。默认 `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1` 时，已在主域 `/portal` 登录的管理员可通过单点树菜单完成 2FA 解锁进入第四态同源 `/admin/zy`（设 `0` 可关闭主域同源管理端）。全部有效 HTML 页面均启用逐响应密码学随机 Nonce 严格 CSP 与 `Cache-Control: no-store`。保留现有会话，用新浏览器验证第二因素和恢复方式后再退出。

从站外以无 Cookie 请求验收，检查原始响应，不跟随重定向。

```bash
for path in /portal /api/portal/me /login /admin /admin/zy; do
  curl -sS -o /dev/null -w "%{http_code} $path\n" "https://charity.example.org$path"
done
curl -sS -o /dev/null -w '%{http_code}\n' https://admin.charity.example.org/login
```

主域依次应为 `200 / 401 / 404 / 404 / 404`（未授权访问 `/login`、`/admin`、`/admin/zy` 严格返回无 CSP、无 `Set-Cookie` 的原始 `404`），管理域登录页应为 `200`。若额外配置了边缘访问控制，先通过该层认证。再验证成员能授权、非成员无法领取密钥。域名迁移后核对「站点设置」中已保存的固定地址，旧值可能仍然生效。

## 4. 管理后台单点树状菜单与等高面板工作台

全站已移除桌面固定侧栏，统一通过左上角**全视口单点树状菜单**切换 `用户 / 贡献 / 管理` 三终端，并呈现 **14 页 42 面板等高 Panel Deck**（支持跨设备云端布局偏好同步）。门户端包含 `大厅 [休栖, 博弈]`、`中心 [凭证, 调用, 个人]`；管理端分组与日常操作如下：

| 树菜单路径 | 日常操作 |
| --- | --- |
| 核心 ▸ 号池 | 在「模型额度」查看各模型余量，在「账号」录入、停用、核对档位 |
| 核心 ▸ 用户 | 核对成员与密钥状态，打开「身份组」弹窗设置等级线及四种状态（`ranked`、`whitelist`、`cosmetic`、`blocked`），执行批量删档或状态调整 |
| 核心 ▸ 配额 | 设置 `Free`、`Pro`、`Ultra` 配额上限，调整四锅池量、申请范围和摇号窗口 |
| 网络 ▸ FLC | 管理出站订阅、策略组、全节点测速和服务探测 |
| 网络 ▸ VPS | 查看七天趋势、组件日志、主备状态，执行「设为主站」 |
| 记录 ▸ 日志 | 按时间、模型、状态码和耗时定位调用异常 |
| 记录 ▸ 审计 | 「申诉工单」处理申诉，「违规调控」复核处罚或解封，「预设禁入」按数字 Discord ID 添加或移除禁入记录 |
| 站点 ▸ 站点 | 核对公告和公开地址，在「用户站点登录页面展示内容」配置登录大门页 |
| 中心 ▸ 凭证 / 调用 / 个人 / 安全 | 查看管理员自身凭证、调用与个人资料；在「安全」管理密码、Discord 绑定、Passkey、TOTP、信任设备会话与手动锁屏 |

## 5. 首次开锅与日常维护

1. **先通出口。** 在「FLClash」导入合规 Clash YAML，执行全节点并发测速，选定出口后检查 Gemini、Claude、ChatGPT、Discord、Google 五项服务。确认代理和控制口仍仅本机可达。
2. **再录账号。** 在管理员自己的 Windows 电脑访问「账号蓄池 → 本地抓号」，下载并运行 `.bat`。在洁净临时 Chrome / Edge 沙盒中登录获授权的账号。每次确认入库后按回车继续，单次下载可在两小时内多号连抓。用完立即删除脚本。手动录入可选「导入 Cookie」，核对目标账号后开始探测。不要把 Cookie 发给他人，也不要在小内存 VPS 上运行浏览器。
3. **按余量开锅。** 用测试成员完成一次小额调用，在「调用日志」和「模型配额」核对扣减。核对「博弈」中的结算结果后再逐步放量。
   - **配额日**按美国太平洋时间 `00:00`（`America/Los_Angeles`）重置。美国实行夏令时期间为北京时间 `15:00`，标准时期间为北京时间 `16:00`。
   - **摇号窗口**按北京时间（`Asia/Shanghai`）排定，默认 `16:00`、`20:00`、`00:00`、`10:00` 开放报名。
4. **维护进程。** 修改环境后用 `bash scripts/linux/run_stack.sh restart`，停机用 `bash scripts/linux/run_stack.sh stop`。重启主机后确认已执行 `start`。排错先查 `status` 与 `data/logs/watchdog.log`，只分享脱敏片段。

## 6. 增加热备与切主

两端使用相同代码版本、同一公网隧道令牌，管理员会话、门户和主备同步的三把密钥按用途对应一致。另建两条独立同步隧道，各回源到所在机器的 `http://127.0.0.1:3001`，只匹配 `^/__zy/peer/.*`，允许 `GET` 和 `POST`，其他路径返回 `HTTP 404`。保持系统时钟同步。

| 配置 | A 机 | B 机 |
| --- | --- | --- |
| 本机同步域名 | `peer-a.charity.example.org` | `peer-b.charity.example.org` |
| `GATEWAY_NODE_ID` | `node-primary` | `node-standby` |
| `GATEWAY_PEER_ROLE` | `primary` | `secondary` |
| `GATEWAY_DEFAULT_PRIMARY` | `node-primary` | `node-primary` |
| `GATEWAY_PEER_URL` | `https://peer-b.charity.example.org` | `https://peer-a.charity.example.org` |
| `CLOUDFLARE_PEER_TUNNEL_TOKEN` | A 机专用令牌 | B 机专用令牌 |
| `GATEWAY_PEER_SYNC_INTERVAL` | `10` | `10` |

先让 A 初始化历史用量分片，再启动空库 B 拉取。两端同步隧道指标均为 `127.0.0.1:20242`。在「VPS监控」核对两端最近同步时间、节点身份、账号和配额。已保存的切主记录优先于环境默认值。正常时备机公网隧道待命，同步隧道保持在线。

手动切换时先点击目标节点「设为主站」，验证新连接承流、旧端待命后再维护旧机。主站失联时备机连续 `3` 次健康检查失败后接管，通常约 `30` 秒，公网恢复还取决于隧道建连。详见[演练与滚动发布步骤](AGENT_BUILD_AND_OPS_GUIDE.md)。

## 7. 无损迁机与失败回退

**先冻结写入，再制作最终快照。** 以下流程用于替换一台主机。双机先切到健康对端，旧节点离线后才能复用其 ID。单机安排维护窗口，等待在途请求结束。新机先装同版本依赖，保持服务停止并隔离公网，禁止向已有生产数据的目录直接导入。

### 旧机导出

在仓库根目录执行。使用新的私有目录，确保有足够空间。记录版本、账号数、用户数、当前额度与最近结算时间。

```bash
umask 077
work=$(mktemp -d)
bash scripts/linux/run_stack.sh stop
bash scripts/linux/run_stack.sh status
EGG_DATA_DIR="$PWD/data" bash scripts/linux/migrate.sh export "$work/site.tar.gz"
(cd "$work" && sha256sum site.tar.gz > site.sha256)
printf '备份目录 %s\n' "$work"
```

迁移包包含 `data/gateway/egg_relay.db` 的一致性备份、存在时的 `.portal_secret`、上游账号及 Mihomo 配置。**包内不含根目录 `.env`。** 单独保全原 `.env`、外部注入密钥和其他本地凭据。压缩包含敏感数据，使用加密通道传输并加密保存，另行核对摘要。保留旧机完整磁盘和原始备份。

### 新机恢复

在新机仓库根目录操作。将备份和摘要放入仅服务用户可读的 `$HOME/restore`，确认来源可信。先核验，任一步失败就停止。

```bash
set -e
umask 077
(cd "$HOME/restore" && sha256sum -c site.sha256)
EGG_DATA_DIR="$PWD/data" bash scripts/linux/migrate.sh import "$HOME/restore/site.tar.gz"
.venv/bin/python -c "import sqlite3; c=sqlite3.connect('file:data/gateway/egg_relay.db?mode=ro',uri=True); print(c.execute('PRAGMA integrity_check').fetchone()[0])"
```

1. 结果必须为 `ok`。通过安全渠道恢复环境配置，确认文件权限为 `600`，核对原门户密钥来源、节点 ID 与本机隧道令牌。先在隔离网络启动，避免旧路由从数据库自动恢复后意外承流。
2. 对照迁前清单，验证管理员登录、已有用户复核、账号档位、配额和出口。双机仅在旧节点确认离线后接通同步，等新节点追平。
3. 放开新机隧道，重复第 3 节外部验收，确认旧密钥仍可调用且只扣一次额度。记录切流时间和首个成功请求，再结束维护。
4. **回退条件**包括校验失败、无法解密、账目不符或登录失败。新机尚无写入时先停新机再恢复旧机。已有新写入时先冻结两端、各自备份并核对增量，确认账目一致后只恢复一个权威节点。
