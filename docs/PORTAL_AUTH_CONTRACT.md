# 雲猫小锅饭 · 门户登录与管理端准入契约

本文约定浏览器可见的身份字段、门户会话和管理端清退流程。JSON 示例仅列出相关字段。

## 1. 模块与身份边界

| 模块 | 职责 |
|---|---|
| `gateway/zy/_routes/*` | `portal.py` 处理门户、布局同步与第四态解锁，`context.py` 校验会话，`admin_core.py` 处理核心管理接口，`admin_lottery_audit.py` 处理摇号审计与批量成员操作 |
| `gateway/zy/_db/*` | `users_keys.py` 管理身份组和密钥，`standing.py` 处理预设禁入，`leases.py` 结算在途请求，`layout_prefs.py` 管理云端面板布局，`admin_settings.py` 管理 2FA 与解锁租约 |
| `gateway/zy/_auth/*` | `crypto_webauthn.py` 提供密码/TOTP/WebAuthn 多 RP 加密原语，`guild_providers.py` 封装 Discord 群组成员核验与角色提供者 |
| `gateway/zy/_peer/*` | `crypto_files.py` 负责主备签名与文件同步，`merge_rules.py` 负责账本、摇号、布局与墓碑合并 |
| `gateway/zy/csp.py` | 为全站有效 HTML 响应生成逐响应密码学随机 Nonce 严格 CSP 与 `Cache-Control: no-store` |
| `gateway/zy/discord_auth.py`、`gateway/zy/identity.py` | Discord 授权、成员复核、浏览器 JSON 脱敏与头像代理 |
| `gateway/zy/web/portal/`、`gateway/zy/web/admin/`、`gateway/zy/web/shared/` | 用户门户、管理控制台及跨端共享外观、Panel Deck、单点树菜单与登录视图 |
| `gateway/zy/peer_sync.py` | 节点间同步调度、权威认证 RPC 与故障切换 |

`identity.py` 中的 `BrowserRoute` 按路由处理 JSON。两端响应均不得暴露成员的明文数字 `discord_id`。此约束也适用于嵌套列表、错误提示和审计记录。

- **门户 `/api/portal/*`** 移除 `discord_id` 和 `member_ref`。成员展示只用 `display_name` 和站内 `avatar_url`，无头像时用空字符串。禁止拼接 Discord CDN 地址。
- **管理端 `/__zy/admin/*`** 保留 `member_ref`，由前端原样回传。匿名引用形如 `m_xxxx`，实际为 `m_` 加 `12` 位十六进制字符。一般成员记录也可能返回 `@username`，预设禁入列表固定使用 `m_` 引用。头像走 `/__zy/admin/avatar/{token}`。

门户成员示例

```json
{
  "logged_in": true,
  "user": {
    "display_name": "小禾",
    "avatar_url": "/api/portal/avatar/abcdef0123456789abcdef0123456789",
    "is_banned": false,
    "is_admin": false,
    "prefs_subject": "u_0123456789abcdef"
  }
}
```

- `user.prefs_subject`（`u_<16hex>`）由门户密钥对成员身份做不可逆 HMAC 派生，仅用于跨设备云端面板布局偏好隔离，不暴露原始 `discord_id`。
- 仅当当前未封禁成员匹配 `admin_discord_id` 时，`user.is_admin` 为 `true`，且顶层附带 `admin_terminal`（包含 `eligible`、`unlocked`、`unlock_expires_at` 及主站失联时的 `auth_unavailable` 等字段）；普通成员与被封禁账号绝不下发 `admin_terminal`。

管理端成员示例

```json
{
  "display_name": "小禾",
  "member_ref": "m_a1b2c3d4e5f6",
  "avatar_url": "/__zy/admin/avatar/abcdef0123456789abcdef0123456789"
}
```

### 1.1 最外层 ASGI 守卫

V3.0 模板默认 `PUBLIC_BASE_URL=`（留空，供本地或 Quick Tunnel 开箱启动；固定主域 Named Tunnel 生产部署示例为 `PUBLIC_BASE_URL=https://charity.example.org`）、`GATEWAY_ADMIN_HOST=`（留空，仅为双域回滚保留配置项）。路由前只接受以下三类 Host。隐身拒绝统一返回 HTTP `404`，正文为 21B `{"error":"not found"}`，不发 `Set-Cookie`（包括 `zy_browser_id`），WebSocket 以 `1008` 关闭。

| Host | 访问边界 |
|---|---|
| `Public` · `charity.example.org` | 封锁 `/__zy/peer/*`。访问 `/api/portal/admin/*` 必须持有未封禁管理员的有效 `zy_portal_session`，否则在路由前隐身拒绝。通过身份检查后仍需验证解锁状态 |
| `Peer` · `peer-a.charity.example.org`、`peer-b.charity.example.org` | Cloudflare 与应用双层只放行 `GET/POST /__zy/peer/*`，仍须通过同步签名校验 |
| `Loopback` · `127.0.0.1:3001` | 仅限本机回环。伪造 `CF-*` 头、未知 Host 和其他裸 IP 均隐身拒绝 |

响应头在发送时写入，不缓冲 SSE。全局使用 `X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`Permissions-Policy: camera=(), microphone=(), geolocation=()`。HTTPS 增加 `Strict-Transport-Security`（HSTS），有效 HTML 增加 `Cross-Origin-Opener-Policy: same-origin`（COOP）、逐响应随机 Nonce CSP 与 `Cache-Control: no-store`。认证跳转的 `302` 也禁用缓存。

## 2. 门户会话

主域的 `GET /` 和 `GET /portal` 返回页面壳。页面先请求 `GET /api/portal/me`，根据状态码和账号状态选择视图。写操作须同源。

| 情况 | `GET /api/portal/me` | 页面行为 |
|---|---|---|
| 未登录、会话失效、租约到期或资格吊销 | `HTTP 401`，常见 `reason` 为 `unauthenticated`、`lease_expired`、`guild_revoked` | 原地显示登录页，读取 `gate` 与 `message`，不请求模型池、密钥或额度 |
| 命中预设禁入 | `HTTP 401`，`reason="user_blacklisted"`，清除 `zy_portal_session` | 强制拒入，不显示申诉视图 |
| 普通封禁期内或申诉处理中 | `HTTP 200`，`logged_in=true`、`user.is_banned=true`、`user_state="banned"` | 仅显示 `ban_info` 和 `standing_notice`，可通过 `POST /api/portal/appeals` 申诉或退出。`/me` 不含 `key`、`quota`、`lottery`，访问 `GET /api/portal/status` 返回 `HTTP 403` |
| 正常登录 | `HTTP 200`，`logged_in=true`、`user.is_banned=false` | 读取 `activation`、`key`、`quota` 和 `lottery`，再请求 `GET /api/portal/status` 获取公告、`public_base_url` 与模型池 `buckets` |

普通封禁期满且没有待处理申诉时，服务端清理旧会话，返回 `HTTP 401` 和 `reason="account_banned"`。前端不可仅凭 `logged_in` 判断是否展示完整门户。

`GET /api/portal/gate` 可单独读取登录页配置。登录页使用 `gate_rules`、`gate_login_btn_text` 和 `login_url`，不展示社区邀请入口。未登录响应示例

```json
{
  "logged_in": false,
  "error": "authentication_required",
  "reason": "unauthenticated",
  "gate": {
    "site_title": "雲猫小锅饭",
    "login_url": "/auth/discord/login",
    "activation_cycle_days": 7
  }
}
```

### 2.1 租约与密钥

普通成员的登录租约为 `7` 天。到期后重新登录 Discord，核验通过后以 `GET /api/portal/me` 返回的当前密钥和额度为准。过期清退会删除旧密钥，重新登录后需核对客户端配置。申诉限定登录不续租、不发密钥。

| 接口 | 行为 |
|---|---|
| `POST /api/portal/activate` | 已退役，返回 `HTTP 410` 和 `endpoint_retired`。移除手动续期按钮 |
| `POST /api/portal/lookup-key` | 已退役，返回 `HTTP 410` 和 `endpoint_retired`。登录后从 `/api/portal/me` 查看额度 |
| `POST /api/portal/rotate-key` | 正常登录后重置个人密钥，保留当日用量 |
| `POST /auth/discord/logout` | 仅接受同源请求，主域 `GET /auth/discord/logout` 返回 `404`。成功退出时清除会话 Cookie。请求头含 `Accept: application/json` 时返回 `HTTP 200` 和 `{"ok":true}`，否则以 `HTTP 302` 返回 `/portal` |

### 2.2 Discord OAuth 与并发回调

1. **发起授权** `GET /auth/discord/login?return_to=/portal` 使用 `identify guilds.members.read`。跳转 Discord 前清除旧 `zy_portal_session`，保留或创建浏览器上下文 `zy_oauth_ctx`。服务端用其 `ctx_hash` 签发一次性 `state`，并设置独立的绑定 Cookie，名称为 `zy_oauth_` 加 `state` 摘要的前 `16` 位，有效期 `600` 秒。
2. **验证绑定** `GET /auth/discord/callback` 核对 `state` 摘要 Cookie 或匹配的浏览器上下文，再一次性消费 `state`。未绑定、过期或重放的回调以 `invalid_oauth_state` 返回登录页，不清除现有会话。
3. **防止乱序覆盖** 同一 `ctx_hash` 下以 `seq` 和 `iat` 判断新旧。在等待节点同步和 Discord 核验前后复查。若回调 `seq` 落后于最新序号，或请求携带的会话 `iat` 晚于 `state` 的 `iat`，只删除该次绑定 Cookie 并跳回 `/portal`，不覆盖或清除较新的会话。
4. **完成登录** 当前有效回调成功后写入 `zy_portal_session`，清除本次绑定 Cookie，以 `HTTP 302` 跳转至带 `login=success` 的 `return_to`。有效回调取消或核验失败时，清除旧会话和本次绑定 Cookie，跳转到 `/portal?reason=...&error=...`。

常见失败原因包括 `oauth_cancelled`、`rate_limited`、`discord_token_exchange_failed`、`discord_api_error`、`not_in_guild`、`guild_pending`、`guild_muted`、`role_required`、`role_blocked` 和 `user_blacklisted`。

### 2.3 跨端面板布局同步与主域第四态管理解锁

管理员在 `https://charity.example.org/portal` 完成 Discord 登录，从单点树菜单选择「管理」，用 TOTP 或主域 Passkey（`rp_id="charity.example.org"`）完成 2FA 后进入第四态同源 `/admin/zy`。可手动锁定，闲置 30 分钟自动锁定。

单主域下，`methods` 与 `last_2fa_protected` 使用相同的计数规则。只计已启用的 TOTP 和 `rp_id == parent` 的可用 Passkey。旧管理域或空 RP 的凭证均不计入。若只剩 TOTP 和旧域凭证，关闭 TOTP 必须被拒绝。

| 接口 | 行为 |
|---|---|
| `GET /api/portal/layout-prefs`、`PUT /api/portal/layout-prefs`、`POST /api/portal/layout-prefs/reset` | 按 `prefs_subject` 读写或重置门户 14 页 42 面板等高 Panel Deck 布局偏好（管理端对应 `GET/PUT /__zy/admin/layout-prefs` 与 `POST /__zy/admin/layout-prefs/reset`） |
| `POST /api/portal/admin/unlock/totp` | 已登录未封禁管理员在主域 `/portal` 提交 TOTP 验证码解锁第四态；默认 `GATEWAY_PUBLIC_SAME_ORIGIN_ADMIN=1` 下签发同源 Host-Only 租约与 `gw_admin`/`gw_csrf`，返回 `/admin/zy?tab=...` |
| `POST /api/portal/admin/unlock/passkey/options`、`POST /api/portal/admin/unlock/passkey/verify` | 主域 Passkey 第四态解锁起签与校验，流程与 TOTP 解锁共用单租约语义 |
| `POST /api/portal/admin/bridge`、`POST /api/portal/admin/lock` | `bridge` 核验当前活跃第四态租约并滑动续期 30 分钟返回目标管理页（主站失联返回 `HTTP 503 cluster_auth_unavailable`）；`lock` 立即撤销当前浏览器租约并清除主域管理 Cookie |
| `GET /__zy/admin/auth/bridge-redeem`、`POST /__zy/admin/auth/touch`、`POST /__zy/admin/auth/lock`、`GET /__zy/admin/auth/session` | 管理端桥票兑付（仅双域回滚时使用）、活跃租约续期、手动锁屏与会话状态查询 |

### 2.4 本地账号同步与应急登录

- `yunma-kitchen-local-login.bat` 直连主域 `POST /api/portal/account-sync`，仅通过请求头 `X-Zy-Sync-Token` 发送 2h 内可复用的签名令牌。按 IP 限流，成功后脚本自动改用响应中的 `next_sync_token`。缺失或无效时，守卫在读取请求体前返回上述无 Cookie 的 21B `404`。
- Discord 不可用时仅允许纯本机 SSH 回环转发。执行 `ssh -N -L 127.0.0.1:3001:127.0.0.1:3001 node-primary`，打开 `http://127.0.0.1:3001/__zy/admin/ssh-sso?t=<ticket>` 或 `http://127.0.0.1:3001/login`。全程留在回环地址。

### 2.5 引擎凭据边界

浏览器不接收引擎凭据。网关以 `GATEWAY_UPSTREAM_API_KEY` 对接 `AISTUDIO_API_KEY`，仅用于 `/v1`、`/v1beta`。`AISTUDIO_WEB_PASSWORD` 仅供内部管理，配置专用推理密钥后禁止密码回退。中断结算和归档规则见[部署规格第 6.2 节](AI_DEPLOY_SPEC.md#62-排空退票与-30-天归档)。

## 3. 管理端身份组与等级线

以下接口要求管理员会话。使用 `GET /__zy/admin/settings` 和 `POST /__zy/admin/settings` 维护登录页配置。身份组规则通过 `primary-roles` 单独读写。

每条 `roles[]` 记录须包含字符串 `role_id`、非空 `name`、整数 `priority` 和 `access`。同一身份组只能出现一次。

| `access` | 准入规则 |
|---|---|
| `blocked` | 命中即拒绝，优先于白名单和等级线，返回 `role_blocked` |
| `whitelist` | 命中即满足准入条件，仍受 `blocked` 限制 |
| `ranked` | 设置等级线后，`priority <= min_ranked_priority` 才达标 |
| `cosmetic` | 仅展示，不授予准入资格 |

启用 `require_gate`、设置非空等级线或配置了白名单时，成员须命中白名单或达到等级线，否则返回 `role_required`。等级线为 `null` 时不按等级放行。

### 3.1 读取、预览与保存

1. `GET /__zy/admin/primary-roles` 读取 `roles`、`min_ranked_priority`、`require_gate` 与 `version`。
2. `POST /__zy/admin/primary-roles/preview-eviction` 提交候选配置，不传 `evict_non_compliant`。仅用本地快照估算，返回活跃人数 `total_active_users`、本地不合规人数 `local_non_compliant_count` 和缺少授权凭据人数 `missing_oauth_token_count`。预览不写库、不清退。
3. `PUT /__zy/admin/primary-roles` 提交完整 `roles` 与门禁设置。将读取的 `version` 作为 `expected_version` 进行乐观锁校验。版本不符返回 `HTTP 409`，重新读取并预览后再提交。关闭等级线且恢复后没有白名单时，须显式确认 `allow_open_gate=true`，否则返回 `HTTP 400`。

### 3.2 实时复核

保存默认只更新配置。随 `PUT` 提交 `evict_non_compliant=true` 时，服务端先保存规则，再用 `asyncio.Semaphore(6)` 限制 Discord 并发复核。复核对象为租约有效、资格正常、未封禁的非管理员。按门禁版本、会话版本和激活时间核对快照，避免迟到结果误清退。

| 返回字段 | 处理结果 |
|---|---|
| `kept_compliant` | 实时核验通过，保留 |
| `evicted_count` | 确认不再合规，清退 |
| `deferred_transient_count` | 临时故障，暂缓 |
| `deferred_unverified_count` | 缺少 OAuth 凭据，暂缓 |
| `deferred_stale_count` | 复核已跳过或成员状态已变化，暂缓 |

五项合计为 `total_active_users`。页面以实时复核的 `evicted_count` 显示实际清退人数。

## 4. 永久数字 ID 预设禁入

管理入口为「用户审计 → 预设禁入」。规则最终锁定 Discord 数字 ID，先于身份组准入检查生效。改名不会解除规则，管理员可主动移除。

| 接口 | 行为 |
|---|---|
| `GET /__zy/admin/pre-blacklist` | 返回 `items[]`，含 `entry_uid`、`member_ref`、`display_name`、`id_locked`、`reason` 与 `hit_count` |
| `POST /__zy/admin/pre-blacklist` | 提交 `targets` 和可选 `reason`。按数字 ID 新增或合并，返回 `added`、`updated`、`evicted`、`total_processed` 与最新 `items` |
| `DELETE /__zy/admin/pre-blacklist/{entry_id}` | 将列表中的 `entry_uid` 原样填入 `{entry_id}`，不要传 `member_ref`。成功返回 `deleted=true`，记录不存在返回 `HTTP 404` |

`targets` 接受字符串或字符串数组，可用空白、中文或英文逗号分隔。每个目标须能唯一确定账号。

- `15–22` 位纯数字 Discord ID，可在首次登录前录入。按字符串传递，避免精度损失。
- 已建档的 `member_ref`，例如 `m_a1b2c3d4e5f6`。
- 当前成员或历史档案中唯一对应一个账号的 `@username`。

陌生或重名的 `@username`、无法解析的 `member_ref`、格式错误的 ID 和当前站点管理员账号均返回 `HTTP 400`。任一目标无效，整批回滚。

```json
{
  "targets": ["m_a1b2c3d4e5f6"],
  "reason": "管理员复核后禁入"
}
```

**清退与结算** 在同一 `BEGIN IMMEDIATE` 事务中写入规则、使旧会话失效、删除个人密钥、取消待开奖报名并释放有效饭票余量。在途请求仍按原 `lease_id` 完成一次结算。迟到扣费会修正已退额度，不扣减新一代饭票余额。

**节点同步** `peer_sync` 同步规则和清退结果，为已删除的密钥、已取消的报名写入墓碑。密钥墓碑永久保留，报名墓碑仅在满 30 天且满足同步确认条件后清理。移除规则时按 `entry_uid` 写入 `pre_blacklist` 墓碑，防止旧快照恢复规则。解除禁入后须重新登录，已清退的密钥和饭票不会自动恢复。

## 5. 成员复核与调用审计

以下成员路径中的 `{discord_id}` 是服务端参数名。管理页面使用返回的 `member_ref` 填入该位置。

| 接口 | 用途 |
|---|---|
| `GET /__zy/admin/keys-overview` | 查看成员资格、租约和近期客户端记录 |
| `PATCH /__zy/admin/discord-users/{discord_id}` | 更新成员状态，支持 `clear_ua_flags=true` 清除告警 |
| `POST /__zy/admin/discord-users/{discord_id}/reverify` | 用服务端保存的 OAuth 凭据实时复核，读取 `verified`、`active`、`reason_code` 和 `message` |
| `POST /__zy/admin/discord-users/batch` | 批量成员操作（`ban`、`unban`、`add_debuff`、`clear_flags`、`revoke_lease` 及彻底删档 `purge_member`） |
| `GET /__zy/admin/model-security` | 查看 `/v1` 客户端 `User-Agent` 观测与告警 |
| `POST /__zy/admin/model-security/policy` | 设置 `mode`、`denylist_patterns` 和 `allowlist_patterns`。`off` 关闭检查，`audit` 只告警，`denylist` 和 `allowlist` 按规则拦截 |
| `POST /__zy/admin/model-security/quick-rule` | 提交 `pattern` 和 `action`，可选 `allow`、`deny`、`remove_allow`、`remove_deny` |
| `POST /__zy/admin/model-security/users/{discord_id}/action` | 提交 `action` 与可选 `reason`，支持 `ban`、`unban`、`clear_flags` 和 `revoke_lease` 等操作 |
| `GET /__zy/admin/logs` | 核对请求记录中的 `client_ua`、`client_ip` 与 `ua_flagged` |

客户端规则按请求匹配。普通封禁、身份组清退和预设禁入分别使用各自的会话处理流程。

### 5.1 批量彻底删档（`POST /__zy/admin/discord-users/batch` · `action="purge_member"`）

系统不提供单成员 `DELETE` 路由，彻底删档统一通过批量接口 `POST /__zy/admin/discord-users/batch` 执行：

- **目标与上限**：`targets` 仅接受稳定 `m_<12hex>` 或数字 Discord ID（不接受模糊 `@username`），单批上限 `200` 人，严禁删除当前 `admin_discord_id`。
- **安全与双机门禁**：强制要求管理员已启用 TOTP/Passkey 2FA、通过 Step-Up 二次验证，且启用主备同步时对端满足 `_peer_supports_purge`（V2.8.2+）就绪校验。
- **逐人提交与部分成功**：服务端在 `asyncio.Semaphore(6)` 限流下逐人独立提交删档事务（清除档案、密钥、未结算报名、偏好及 OAuth 凭据并写入双机同步墓碑），响应返回逐项 `results` 数组，整批可能部分成功，调用方须逐项核对结果。
