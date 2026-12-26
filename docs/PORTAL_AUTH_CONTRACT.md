# 雲猫小锅饭 · 门户登录与管理端准入契约

本文约定浏览器可见的身份字段、门户会话和管理端清退流程。JSON 示例仅列出相关字段。

## 1. 模块与身份边界

| 模块 | 职责 |
|---|---|
| `gateway/zy/_routes/*` | `portal.py` 处理门户与 OAuth 回调，`context.py` 校验会话，`admin_core.py` 处理管理接口 |
| `gateway/zy/_db/*` | `users_keys.py` 管理身份组和密钥，`standing.py` 处理预设禁入，`leases.py` 结算在途请求 |
| `gateway/zy/discord_auth.py`、`gateway/zy/identity.py` | Discord 授权、成员复核、浏览器 JSON 脱敏与头像代理 |
| `gateway/zy/web/portal/`、`gateway/zy/web/admin/` | 用户门户与管理控制台 |
| `gateway/zy/peer_sync.py` | 节点间同步规则、账本与删除墓碑 |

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
    "is_banned": false
  }
}
```

管理端成员示例

```json
{
  "display_name": "小禾",
  "member_ref": "m_a1b2c3d4e5f6",
  "avatar_url": "/__zy/admin/avatar/abcdef0123456789abcdef0123456789"
}
```

## 2. 门户会话

用户域名的 `GET /` 和 `GET /portal` 返回页面壳。页面先请求 `GET /api/portal/me`，根据状态码和账号状态选择视图。写操作须同源。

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
| `POST /auth/discord/logout` | 清除会话 Cookie。请求头含 `Accept: application/json` 时返回 `HTTP 200` 和 `{"ok":true}`，否则以 `HTTP 302` 返回 `/portal` |

### 2.2 Discord OAuth 与并发回调

1. **发起授权** `GET /auth/discord/login?return_to=/portal` 使用 `identify guilds.members.read`。跳转 Discord 前清除旧 `zy_portal_session`，保留或创建浏览器上下文 `zy_oauth_ctx`。服务端用其 `ctx_hash` 签发一次性 `state`，并设置独立的绑定 Cookie，名称为 `zy_oauth_` 加 `state` 摘要的前 `16` 位，有效期 `600` 秒。
2. **验证绑定** `GET /auth/discord/callback` 核对 `state` 摘要 Cookie 或匹配的浏览器上下文，再一次性消费 `state`。未绑定、过期或重放的回调以 `invalid_oauth_state` 返回登录页，不清除现有会话。
3. **防止乱序覆盖** 同一 `ctx_hash` 下以 `seq` 和 `iat` 判断新旧。在等待节点同步和 Discord 核验前后复查。若回调 `seq` 落后于最新序号，或请求携带的会话 `iat` 晚于 `state` 的 `iat`，只删除该次绑定 Cookie 并跳回 `/portal`，不覆盖或清除较新的会话。
4. **完成登录** 当前有效回调成功后写入 `zy_portal_session`，清除本次绑定 Cookie，以 `HTTP 302` 跳转至带 `login=success` 的 `return_to`。有效回调取消或核验失败时，清除旧会话和本次绑定 Cookie，跳转到 `/portal?reason=...&error=...`。

常见失败原因包括 `oauth_cancelled`、`rate_limited`、`discord_token_exchange_failed`、`discord_api_error`、`not_in_guild`、`guild_pending`、`guild_muted`、`role_required`、`role_blocked` 和 `user_blacklisted`。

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

**节点同步** `peer_sync` 同步规则和清退结果，为已删除的密钥、已取消的报名写入持久墓碑。移除规则时按 `entry_uid` 写入 `pre_blacklist` 墓碑，防止旧快照恢复规则。解除禁入后须重新登录，已清退的密钥和饭票不会自动恢复。

## 5. 成员复核与调用审计

以下成员路径中的 `{discord_id}` 是服务端参数名。管理页面使用返回的 `member_ref` 填入该位置。

| 接口 | 用途 |
|---|---|
| `GET /__zy/admin/keys-overview` | 查看成员资格、租约和近期客户端记录 |
| `PATCH /__zy/admin/discord-users/{discord_id}` | 更新成员状态，支持 `clear_ua_flags=true` 清除告警 |
| `POST /__zy/admin/discord-users/{discord_id}/reverify` | 用服务端保存的 OAuth 凭据实时复核，读取 `verified`、`active`、`reason_code` 和 `message` |
| `GET /__zy/admin/model-security` | 查看 `/v1` 客户端 `User-Agent` 观测与告警 |
| `POST /__zy/admin/model-security/policy` | 设置 `mode`、`denylist_patterns` 和 `allowlist_patterns`。`off` 关闭检查，`audit` 只告警，`denylist` 和 `allowlist` 按规则拦截 |
| `POST /__zy/admin/model-security/quick-rule` | 提交 `pattern` 和 `action`，可选 `allow`、`deny`、`remove_allow`、`remove_deny` |
| `POST /__zy/admin/model-security/users/{discord_id}/action` | 提交 `action` 与可选 `reason`，支持 `ban`、`unban`、`clear_flags` 和 `revoke_lease` 等操作 |
| `GET /__zy/admin/logs` | 核对请求记录中的 `client_ua`、`client_ip` 与 `ua_flagged` |

客户端规则按请求匹配。普通封禁、身份组清退和预设禁入分别使用各自的会话处理流程。
