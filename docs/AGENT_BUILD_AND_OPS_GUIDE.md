# Yunma-Kitchen · AI Agent 自动化公益建站与双机容灾实战指南

把本文件、仓库和第 3 节的一段任务模板交给 Antigravity、Codex 或 Claude Code。首次建站从 A 开始，已有稳定单站再用 B，日常发布用 C。具体命令、环境变量与恢复步骤见[人工部署与无损迁机手册](DEPLOYMENT_GUIDE_ZY.md)。

**交付标准**是站长能独立登录、成员能完成一次授权调用、未授权访问被拒绝、备份能在隔离环境恢复。Agent 只交付版本号、节点别名、检查时间、状态码和回退步骤。所有示例域名都要替换。

## 1. 架构总览与多 Agent 职责编排建议

单 Agent 全栈模式适合首次部署。按“只读盘点 → 生成变更清单 → 本机启动 → 配置平台 → 灰度验收”顺序执行。开始前写下当前版本、数据位置、谁有权切流。涉及线上写入时只允许一个会话操作同一资源。

四会话协同时，先由主控冻结版本，再由运维和平台会话对齐路由，UI 会话在测试环境并行工作。

| 会话 | 独占职责 | 交给下一位的结果 |
| --- | --- | --- |
| 主控代码架构 | 审查依赖、接口和数据迁移，合并发布 | 发布版本、兼容范围、回退条件 |
| 双机 SSH 运维总控 | 安装、备份、同步、切主与恢复 | 两端探针、同步时间、当前承流节点 |
| UI 定制 | 门户文案、全视口单点树状菜单、14 页 42 面板等高工作台与双视口验收 | 按[门户接口契约](PORTAL_AUTH_CONTRACT.md)核对的脱敏截图 |
| 域名与 Cloudflare / Discord 平台控制 | 域名、隧道、缓存、OAuth 回调 | 主机名与路径映射、外部访问结果 |

网关提供成员门户 `/portal` 和管理控制台 `/admin/zy`。原生部署中，公网隧道与私有同步隧道都回源到网关。`aistudio-api` 是内部无头引擎，仅提供 API，无独立管理网页或交互式 `/docs`，不接入公网隧道。

全站已移除桌面固定侧栏，统一采用**全视口单点树状菜单与 14 页 42 面板等高工作台**（`用户 / 贡献 / 管理` 三终端层级）。门户端包含 `大厅 [休栖, 博弈]`、`中心 [凭证, 调用, 个人]`；管理端包含 `核心 [号池, 用户, 配额]`、`网络 [FLC, VPS]`、`记录 [日志, 审计]`、`站点 [站点]`、`中心 [凭证, 调用, 个人, 安全]`。具体模块操作见[人工手册第 4 节](DEPLOYMENT_GUIDE_ZY.md#4-管理后台单点树状菜单与等高面板工作台)。

| 本机监听 | 进程与用途 |
| --- | --- |
| `127.0.0.1:3001` | Gateway，鉴权、门户、管理、配额与对端签名请求 |
| `127.0.0.1:8080` | `aistudio-api` 内部推理、账号调度和状态查询，健康检查用 `/health` |
| `127.0.0.1:7890` / `127.0.0.1:9090` | Mihomo 出站代理 / 控制 API |
| `127.0.0.1:20241` / `127.0.0.1:20242` | cloudflared 公网隧道 / 私有同步隧道的本机指标 |

目标是外网零裸露端口。先验证私网 SSH 或带外控制台可用，再收紧入站策略。同步专用域名仍需签名认证和路径限制。

## 2. 建站前准备清单

- [ ] `1–2` 台 Linux VPS，每台至少 `1 GB` 内存。提供主机别名、受限 SSH 权限、安装目录及备份目的地，确认时间同步与磁盘余量。
- [ ] 一个由 Cloudflare 托管的域名。仅发布一个主域，双机另设两个独立同步子域。提供已授权的隧道管理方式。
- [ ] Discord Developer Application 的 Client ID、Client Secret、目标社区 Guild ID、所需和禁入的身份组 ID。准备一名合规成员和一个无权限测试身份。
- [ ] 经授权且符合服务条款的 Clash YAML 出站订阅，确认允许的地区和流量预算。
- [ ] 站长有权用于社区服务的个人 Google AI Studio 账号。先确认共享范围、额度和数据处理授权，由本人在本地完成登录。

交给 Agent 的是密钥保管位置与注入权限。不要把密码、Cookie、订阅地址、隧道凭据、验证码或私钥粘进提示词、Git、工单或截图。缺少权限时列出待办并停在放流之前。

### 独立部署引擎容器

`aistudio-api/docker-compose.deploy.yml` 使用 `build: .` 本地构建。将同一版本的完整 `aistudio-api/` 构建目录交给部署主机，保留 `Dockerfile`、源码、依赖清单和构建脚本。仅复制编排文件无法构建。仓库的 `.agents/` 用于本地开发门禁，外部部署和运行均不依赖它。

通过密钥管理器注入环境变量。网关 `GATEWAY_UPSTREAM_API_KEY` 对应引擎 `AISTUDIO_API_KEY`，仅用于 `/v1`、`/v1beta` 推理。`GATEWAY_UPSTREAM_ADMIN_PASSWORD` 对应 `AISTUDIO_WEB_PASSWORD`，仅用于内部管理。两组凭据必须不同，设置专用推理密钥后禁止回退到管理密码。以下命令从仓库根目录执行，缺少凭据时停止。

```bash
cd aistudio-api
docker compose -f docker-compose.deploy.yml -f - up -d --build <<'YAML'
services:
  aistudio-api:
    environment:
      AISTUDIO_API_KEY: ${AISTUDIO_API_KEY:?required}
      AISTUDIO_WEB_PASSWORD: ${AISTUDIO_WEB_PASSWORD:?required}
      EGG_INTERNAL_RELAY_SECRET: ${EGG_INTERNAL_RELAY_SECRET:?required}
YAML
curl -fsS --retry 6 --retry-connrefused http://127.0.0.1:8080/health
```

该编排只启动引擎，默认端口仅本机可达。分机时按[部署与管理手册](DEPLOY_AND_ADMIN_GUIDE.md)配置私网并单独启动网关。`scripts/linux/run_stack.sh` 会启动本机引擎并覆盖 `GATEWAY_UPSTREAM`，只用于同机部署。

## 3. Agent 建站提示词模板

### 模板 A · 单主域建站与 Cloudflare 接入

```text
请按本仓库两份部署指南，为已授权的单台 Linux 主机部署 Yunma-Kitchen。
先核对版本、架构、现有进程、数据与可恢复备份。发现旧站先保全，禁止重新初始化。
从密钥管理器读取配置，禁止回显。按人工手册运行 install_native.sh，关闭临时隧道。
保持 GATEWAY_ADMIN_HOST= 留空，核对引擎推理与管理凭据独立，先验证 SSH 回环登录。
仅将 charity.example.org 经 Named Tunnel 回源至本机网关，保留 Host，禁用动态缓存。
登记唯一 Discord 回调 https://charity.example.org/auth/discord/callback。
陪同站长完成管理认证、出站测试和首个账号导入。用普通成员验证登录、饭票与一次小额请求。
按手册逐项报告外部状态码。匿名访问主域管理路径未返回 404、非成员可进入或凭据出现在日志时，
立即撤下新路由，保留数据，报告失败步骤及回退结果。
```

### 模板 B · 双 VPS 固定主站与热备接管

```text
将已验收的站点扩为双机。先备份并确定唯一权威库，保留原有节点 ID 和加密密钥。
新建时用 node-primary 和 node-standby，角色分别为 primary 和 secondary。
两端明确配置相同的 GATEWAY_DEFAULT_PRIMARY，检查数据库中是否已有切主记录。
共用公网隧道，每台另设独立同步隧道，分别发布 peer-a.charity.example.org 与
peer-b.charity.example.org，在 Cloudflare 和应用层均只放行 GET/POST /__zy/peer/*。每台的 GATEWAY_PEER_URL 指向另一台。
先让主站完成用量分片初始化，再让空备机拉取。核对双向成功时间、账号数、配额与登录。
正常时只让主站承流。按第 6 节先做手动切主，再在维护窗口模拟主站断网。
记录连续三次失败、热备接管、首个成功请求及恢复回切时间。目标约 30 秒，报告实测值。
若两端同时承流且无法收敛，隔离异常节点，暂停写操作并核对账目。
```

### 模板 C · 日常滚动更新与排空

```text
目标是用户无感发布。先确认当前承流节点、版本、同步状态、备份可恢复性及新旧版本互通性。
严禁覆盖或删除 data/、egg_relay.db、.portal_secret、.env。只发布核准的代码和依赖，
禁止整目录镜像删除。遇到不兼容迁移、无法回滚或同步异常，停止滚动发布。
1. 保持主站在线，只更新热备。按第 6 节排空并重启，核验本机网关、上游、同步与待结算清单。
2. 在 VPS监控 将已验收的热备设为主站。确认新公网连接已建立、两端主站一致、
   外部登录和小额调用成功、旧节点已待命且在途请求已结束，再动旧节点。
3. 更新旧节点，验证追平。需要恢复原主站时按同样顺序切回，否则保持当前主站。
4. 任一验收失败，保留健康版本承流，回退故障节点代码并重新验证。禁止用旧库冲掉新写入。
交付两端版本、切换时间线、错误率、最长请求中断及回退点。长连接中断须如实记录。
```

## 4. 核心安全加固规范

1. **主域管理** V3.0 默认 `GATEWAY_ADMIN_HOST=`（留空，仅供双域回滚）和 `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1`。撤下旧管理子域路由。管理员在 `https://charity.example.org/portal` 用 Discord 登录，从单点树菜单用 TOTP 或主域 Passkey（`rp_id="charity.example.org"`）完成 2FA，进入第四态同源 `/admin/zy`。`last_2fa_protected` 禁止删除最后一种可用因素，只计 TOTP 和 `rp_id == parent` 的可用 Passkey。旧域与空 RP 凭证不计。
2. **首次设置与 Discord 宕机应急** 只用 `ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary` 转发至本机。访问 `http://127.0.0.1:3001/__zy/admin/ssh-sso?t=<ticket>` 或 `http://127.0.0.1:3001/login`，不得跳转公网。首次绑定 Discord、设置强密码并验证 TOTP。另开浏览器验证主域解锁后再断开转发。
3. **Host 白名单** 最外层 ASGI 守卫只认 `Public`、`Peer` 和 `Loopback`。未知 Host、非回环裸 IP、带伪造 `CF-*` 头的回环请求均返回 21B `404 {"error":"not found"}`，无 `Set-Cookie`，WebSocket 以 `1008` 关闭。Peer 按模板 B 双重限制。Public 封锁 `/__zy/peer/*`，非管理员访问 `/api/portal/admin/*` 在路由前收到同一隐身响应。匿名访问 `/login`、`/admin`、`/admin/zy` 和 `GET /auth/discord/logout` 返回 `404`，退出仅允许同源 `POST /auth/discord/logout`。
4. **分离密钥。** 新站分别为 `GATEWAY_ADMIN_SECRET`、`GATEWAY_PORTAL_SECRET`、`GATEWAY_PEER_SECRET` 生成独立的 `32` 字节安全随机值。双机按用途一一相同。各网关与对应引擎另用一致的 `EGG_INTERNAL_RELAY_SECRET`。旧站保留原门户密钥与文件，否则已有密文可能无法解密。
5. **响应与缓存** 动态页面、API 和带会话请求绕过边缘缓存。核验 `X-Content-Type-Options: nosniff`、`Referrer-Policy`、`Permissions-Policy`、HTTPS 的 HSTS 和 HTML 的 COOP、逐响应随机 Nonce CSP 与 `Cache-Control: no-store`。用隔离浏览器确认身份与额度互不串用，确认 SSE 无额外缓冲。

## 5. 上游账号蓄池与日常公益运营指南

- **开站前**在「FLClash」导入订阅，运行全节点并发测速，选定出口后做 Gemini、Claude、ChatGPT、Discord、Google 五项服务探测。分开记录延迟和服务可达性，再做一次真实小额调用。
- **录入账号** 从主域「账号蓄池 → 本地抓号」下载 `yunma-kitchen-local-login.bat`，在管理员自己的 Windows 电脑运行。脚本直连主域 `POST /api/portal/account-sync`，通过 `X-Zy-Sync-Token` 传递 2h 可复用签名令牌，每次成功后自动换用 `next_sync_token`。缺失或无效时在读请求体前返回无 Cookie 的 21B `404`。核对账号和档位后删除脚本。
- **分配四锅**前核对 `Free`、`Pro`、`Ultra` 可用额度。配额日按美国太平洋时间零点重置，四锅按北京时间 `16:00`、`20:00`、`00:00`、`10:00` 开窗。逐锅核对池总量、申请上下限、权重、保底和惩罚参数。「博弈」中的概率仅供参考，以结算记录为准。

### 用户审计与客户端策略

| 后台路径 | 处理方式 |
| --- | --- |
| 用户审计 → 申诉工单 | 对照摇号窗口和调用日志，复核申诉并记录裁决理由 |
| 用户审计 → 违规调控 | 核查处罚、冻结或封禁记录，按复核结果调整处罚、解冻或解封 |
| 用户审计 → 预设禁入 | 核对数字 Discord ID 后添加或移除。命中时优先拒绝登录，改名无法绕过 |

`/v1` 的 `User-Agent`（UA）策略单独管理。先用 `UA_FILTER_MODE=audit` 观察请求，结合调用频率和日志复核后再决定是否启用 `denylist` 或 `allowlist`。多人可能使用相同客户端，不能仅凭 UA 将成员列入预设禁入。

## 6. 故障排查与主备容灾演练

原生同机部署时，从仓库根目录执行 `bash scripts/linux/run_stack.sh status`，在「VPS监控」对照两台机器的 `7` 天负载趋势与在线组件日志。先记下故障开始时间，再按现象定位。

| 现象 | 首查与下一步 |
| --- | --- |
| 本机正常，公网失败 | 看公网隧道是否处于待命，核验承流节点的连接、Host、回源及缓存规则 |
| OAuth 循环或验证失败 | 比对回调协议、主机名、路径、系统时间与两端签名密钥配置，重新发起一次登录 |
| 上游请求超时 | 对比内存峰值、账号有效性和五项探测，先单节点复测，再决定是否换出口 |
| 对端长期离线 | 查同步隧道日志、对端地址、签名与时钟偏差，确认路径允许 `GET` 和 `POST` |

### 滚动发布核对

- `run_stack.sh` 依次停止 `watchdog → cloudflared → gateway → cloudflared_peer → aistudio → mihomo`。网关用 `55s` 排空，最多 `5s` 收尾结算。启动脚本留 `65s`，systemd 设 `TimeoutStopSec=75s`，网关先于上游和同步隧道退出。排空期间新 `/v1*`、`/v1beta*` 请求在预冻前返回 `503` 和 `Retry-After: 5`。
- 先核对并补交 `pending_settlements`。对端重启须有显式 `pending_lease_ids`，缺字段时等待。排除在途和待补交项后，确认中断未结算的 `reserved` 租约已自动释放退票。
- 核对首次迁移截止水位内的 `orphaned_locked` 用户租约按 `lease_id` 只退一次。同代有效票原位恢复，已过期、退回或跨代且仍符合资格时另发独立 24h 补偿票。切主后核对防重账本。
- 核对 30 天 TTL 清理前已保存授权汇总，清理后待结算租约、`api_key_used` 终身计数、永久及未确认同步的墓碑仍在。新节点拉取后历史用量不得归零。

### 演练顺序

1. 低峰期暂停发布，确认备份、带外控制台及双向同步正常。持续从站外探测门户并记录时间。先在「VPS监控」点击目标节点的「设为主站」，验证新站承流、旧站待命，再切回。
2. 在授权窗口临时断开主站业务网络，保留带外恢复通道。观察备机约每 `10` 秒检查一次，连续 `3` 次失败后进入 `failover`。分别记录故障到接管、接管到公网首个成功请求的耗时。隧道建立与探测相位会影响总时长。
3. 恢复主站网络，确认指定主站健康、备机回到 `standby`，两端近期记录已同步。复查故障窗口的额度、撤销操作与摇号结算。仅同步链路中断时两端可能同时工作，先隔离一端再对账，禁止盲目合库。
