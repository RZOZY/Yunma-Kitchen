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
GATEWAY_ADMIN_HOST=
GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1
GATEWAY_PUBLIC_REQUIRE_PORTAL=1
AUTO_QUICK_TUNNEL=0
GATEWAY_QUICK_ALLOW_ADMIN=0
DISCORD_REDIRECT_URI=https://charity.example.org/auth/discord/callback
UA_FILTER_MODE=audit
```

- 新站用密码管理器生成三份独立的 `32` 字节随机值，分别保存为 `GATEWAY_ADMIN_SECRET`、`GATEWAY_PORTAL_SECRET`、`GATEWAY_PEER_SECRET`。单机留空 `GATEWAY_PEER_URL`。迁机沿用原密钥。
- `GATEWAY_ADMIN_HOST=` 留空，仅为双域回滚保留。Discord 应用只登记主域回调 `https://charity.example.org/auth/discord/callback`，授权范围为 `identify guilds.members.read`。填写 `DISCORD_CLIENT_ID`、`DISCORD_CLIENT_SECRET`、`DISCORD_ALLOWED_GUILD_IDS` 和 `DISCORD_GUILD_NAME`。多个 Guild ID 用逗号分隔，按需配置 `DISCORD_REQUIRED_ROLE_IDS` 与 `DISCORD_BLOCKED_ROLE_IDS`。
- 将 `GATEWAY_UPSTREAM_API_KEY` 作为 `AISTUDIO_API_KEY` 注入引擎，仅用于 `/v1`、`/v1beta` 推理。`GATEWAY_UPSTREAM_ADMIN_PASSWORD` 对应 `AISTUDIO_WEB_PASSWORD`，仅用于引擎内部管理。专用推理密钥启用后不再回退到管理密码。网关管理员密码和共享转发密钥 `EGG_INTERNAL_RELAY_SECRET` 各自独立，旧站升级须拆分曾复用的值。

## 3. 启动、接入隧道与验收

```bash
bash scripts/linux/run_stack.sh start
bash scripts/linux/run_stack.sh status
curl -fsS -o /dev/null http://127.0.0.1:3001/api/portal/gate
curl -fsS -o /dev/null http://127.0.0.1:8080/health
ss -lnt
```

核对网关、引擎及 Mihomo 均只监听回环。首次配置与 Discord 宕机应急均只走纯本机 SSH 回环。用自己的 SSH 别名替换 `node-primary`，在本机运行以下命令。

```bash
ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary
```

打开 `http://127.0.0.1:3001/login`，或持有效票据打开 `http://127.0.0.1:3001/__zy/admin/ssh-sso?t=<ticket>`。全程留在回环地址。首次在「中心 ▸ 安全」设置强密码、绑定管理员 Discord、启用并验证 TOTP。确认恢复入口可用后再限制公网入站。

Cloudflare Named Tunnel 只发布 `charity.example.org`，保留原始 Host，外部使用 HTTPS，回源到本机 `http://127.0.0.1:3001`。撤下旧管理子域路由，禁止主域转发 `/__zy/peer/*`。私下设置 `CLOUDFLARE_TUNNEL_TOKEN`。动态页面、认证、API、流式请求与会话全部绕过缓存。运行 `bash scripts/linux/run_stack.sh restart`，公网隧道指标仅监听 `127.0.0.1:20241`。

另开浏览器访问 `https://charity.example.org/portal`，用 Discord 登录，从单点树菜单用 TOTP 完成 2FA，进入第四态同源 `/admin/zy`。在主域注册并测试 Passkey（`rp_id="charity.example.org"`），以后可任选其一解锁。`last_2fa_protected` 只计 TOTP 与 `rp_id == parent` 的可用 Passkey，旧域或空 RP 凭证不计。验证后再关闭回环会话与转发。

从站外匿名验收，不跟随重定向。下列命令只打印状态码、响应字节数和路径。

```bash
for path in /portal /api/portal/me /login /admin /admin/zy /api/portal/admin/bridge /__zy/peer/ /auth/discord/logout; do
  curl -sS -o /dev/null -w "%{http_code} %{size_download} $path\n" "https://charity.example.org$path"
done
```

前两项依次为 `200`、`401`，其余为 `404`。按[验收清单](AI_DEPLOY_SPEC.md)再核对以下边界。

- 最外层 ASGI 守卫只接受 `Public`、`Peer` 和 `Loopback`。未知 Host、非回环裸 IP、带伪造 `CF-*` 头的回环请求均返回 21B `404 {"error":"not found"}`，无 `Set-Cookie`，WebSocket 以 `1008` 关闭。
- Public 上匿名或普通成员访问 `/api/portal/admin/*` 在路由前收到同一隐身响应。`GET /auth/discord/logout` 返回 `404`，只允许同源 `POST /auth/discord/logout`。验证成员能授权、非成员无法领取密钥，迁域后核对「站点设置」保存的地址。
- 核对 `X-Content-Type-Options: nosniff`、`Referrer-Policy`、`Permissions-Policy`、HTTPS 的 HSTS 和 HTML 的 COOP、逐响应随机 Nonce CSP 与 `Cache-Control: no-store`。确认 SSE 实时到达，无额外缓冲。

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
2. **再录账号。** 从「账号蓄池 → 本地抓号」下载 `yunma-kitchen-local-login.bat`，在自己的 Windows 电脑逐个登录获授权账号，确认入库后继续，用完删除脚本。脚本直连主域 `POST /api/portal/account-sync`，用 `X-Zy-Sync-Token` 发送 2h 可复用签名令牌，成功后自动改用 `next_sync_token`。缺失或无效时，网关在读请求体前返回无 Cookie 的 21B `404`。切勿分享脚本、令牌或 Cookie。
3. **按余量开锅。** 用测试成员完成一次小额调用，在「调用日志」和「模型配额」核对扣减。核对「博弈」中的结算结果后再逐步放量。
   - **配额日**按美国太平洋时间 `00:00`（`America/Los_Angeles`）重置。美国实行夏令时期间为北京时间 `15:00`，标准时期间为北京时间 `16:00`。
   - **摇号窗口**按北京时间（`Asia/Shanghai`）排定，默认 `16:00`、`20:00`、`00:00`、`10:00` 开放报名。
4. **维护进程。** 修改环境后用 `bash scripts/linux/run_stack.sh restart`，停机用 `bash scripts/linux/run_stack.sh stop`。重启主机后确认已执行 `start`。排错先查 `status` 与 `data/logs/watchdog.log`，只分享脱敏片段。

### 停机与恢复核对

- 先停公网入口，保持引擎和同步隧道在线，待网关排空后再停。Uvicorn 排空 `55s`，结算收尾最多 `5s`，`run_stack.sh` 等待 `65s`，systemd 设置 `TimeoutStopSec=75s`。排空期间新 `/v1*` 和 `/v1beta*` 请求在预冻前收到 `503` 和 `Retry-After: 5`。
- 重启先核对并补交 `pending_settlements`。对端重启时须等快照明确提供 `pending_lease_ids`，排除待结算项后，才自动释放中断未结算的 `reserved` 预冻并退票。
- 首次迁移固定历史截止时间。核对截止前 `orphaned_locked` 用户租约按 `lease_id` 只退一次。同代有效票原位恢复，过期、已退回或跨代且符合资格时，另发独立 24h 补偿票。
- 30 天 TTL 清理前先保存授权汇总。核对旧终态租约和分片按条件清理，待结算项、`api_key_used` 终身计数及未确认同步的墓碑仍保留。

## 6. 增加热备与切主

两端使用相同代码版本、同一公网隧道令牌，管理员会话、门户和主备同步的三把密钥按用途对应一致。另建两条独立同步隧道，各回源到所在机器的 `http://127.0.0.1:3001`，在 Cloudflare 与应用层双重限制 Peer 仅可 `GET/POST /__zy/peer/*`，其他请求隐身拒绝。保持系统时钟同步。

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
