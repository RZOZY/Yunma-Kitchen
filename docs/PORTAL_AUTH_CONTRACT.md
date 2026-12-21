# 雲妈小锅饭 · 门户强门禁、类脑身份组核验与防贩子/防脚本前后端接口契约

> **用途**：本契约用于对齐 **后端代码会话** 与 **前端 UI 会话** 的并行开发边界，确保双方零文件冲突、接口字段一次对齐。

---

## 一、并行开发文件所有权边界（严禁跨界修改）

| 会话 | 独占负责文件 | 说明 |
| :--- | :--- | :--- |
| **后端会话** | `gateway/gateway.py`<br>`gateway/zy/db.py`<br>`gateway/zy/discord_auth.py`<br>`gateway/zy/routes.py`<br>`gateway/zy/token_crypto.py`（新增）<br>`gateway/zy/ua_security.py`（新增）<br>`gateway/zy/tests/*` | OAuth2 `guilds.members.read` 核验、加密 `refresh_token` 静默复核、门户 API 401 强门禁、饭票周期续期、`/v1` User-Agent 审计与拦截引擎 |
| **UI 会话** | `gateway/zy/portal_ui.py`<br>`gateway/zy/admin_zy_ui.py`<br>`gateway/zy/ui_theme.py`<br>`gateway/admin_ui.py` | 门户未登录全屏大门（参考 S喵猫神庙进门体验）、登录后饭票周期续期卡片、管理后台身份组白/黑名单与续期配置、后台 UA 模型安全审计面板 |

---

## 二、门户端接口契约（面向 `gateway/zy/portal_ui.py`）

### 1. 页面壳入口
- **`GET /`**、**`GET /portal`** → `200 text/html`（返回 `PORTAL_HTML` 单页应用壳）。
- **核心交互原则（对齐 S喵在线大赌场）**：
  - 页面初始化时先请求 `GET /api/portal/me`（过渡态如“正在推开小锅饭大门……”）。
  - 若返回 **HTTP `401`**：**不跳转 URL**，直接在原地渲染**全屏登录大门（Gate View）**，仅展示 `gate` 字段中的品牌标题、副标题、规则说明、OAuth 报错提示条（读取 URL `?reason=...&error=...`）以及唯一的 **「用 Discord 验证类脑身份进入」** 按钮（跳转 `/auth/discord/login`）。
  - **严禁在未登录态请求或展示**模型桶余量、上游健康度、`/v1` 接入地址或任何查 Key 输入框。
  - 若返回 **HTTP `200`（`logged_in: true`）**：进入正式门户视图，再并行请求 `GET /api/portal/status` 拉取模型池健康度与酒馆 `/v1` 接入配置。

---

### 2. `GET /api/portal/me` —— 登录态握手与个人饭票详情

#### 未登录 / 会话失效 / 被封禁 / 退群或掉身份组吊销 → **HTTP `401`**
```json
{
  "logged_in": false,
  "error": "authentication_required",
  "reason": "unauthenticated",
  "message": "请先使用 Discord 验证类脑社区成员身份后进入门户",
  "gate": {
    "site_title": "雲妈小锅饭",
    "gate_subtitle": "",
    "discord_guild_name": "类脑ΟΔΥΣΣΕΙΑ",
    "discord_guild_invite_url": "",
    "discord_configured": true,
    "login_url": "/auth/discord/login",
    "activation_cycle_days": 7
  }
}
```
> **UI 强约束**：
> - **严禁展示任何社区邀请链接/邀请按钮**（不允许外泄或开放邀请入口；后台配置页也应移除“社区服务器邀请链接”输入框）。
> - 大门标题仅保留纯净的 `雲妈小锅饭`，**不要在标题旁渲染“类脑专属”徽章，也不要渲染大门副标题**。
> - 规则列表中左侧 SVG 小图标须与首行文字严格水平居中对齐（如使用固定行高 `line-height: 1.5` 搭配图标容器 `height: 1.5em; display: inline-flex; align-items: center;`）。
> `reason` 可能值：
> - `"unauthenticated"`：尚未登录或登录态已过期
> - `"account_banned"`：账号已被管理员限制使用（`message` 含封禁原因）
> - `"guild_revoked"`：静默复核发现已退出服务器、失去必选身份组或被群内禁言（`message` 含具体原因，重新合规后再次点 Discord 登录即可恢复）

*(补充：`GET /api/portal/gate` 也提供 `200 OK` 返回上述 `gate` 对象，按需选用。)*

#### 已登录且身份有效 → **HTTP `200`**
```json
{
  "logged_in": true,
  "user": {
    "discord_id": "123456789012345678",
    "username": "egg_fan",
    "global_name": "发蛋群友",
    "avatar": "a_123456abcdef",
    "avatar_url": "https://cdn.discordapp.com/avatars/123456789012345678/a_123456abcdef.png",
    "guild_id": "111222333444555666",
    "guild_verified_at": 1766073600.0,
    "guild_status": "active",
    "roles": ["999888777666555444"],
    "tier_id": "default",
    "tier_name": "公益默认档",
    "is_banned": false
  },
  "activation": {
    "required": true,
    "active": true,
    "cycle_days": 7,
    "activated_at": 1766073600.0,
    "activated_until": 1766678400.0,
    "remaining_seconds": 604800
  },
  "key": {
    "key_value": "sk-egg-...",
    "key_preview": "sk-egg-****...",
    "enabled": true,
    "save_payload": false
  },
  "quota": {
    "pt_date": "2026-12-18",
    "next_reset_ts": 1766131200.0,
    "seconds_until_reset": 28800,
    "tier_id": "default",
    "tier_name": "公益默认档",
    "rpm_limit": 10,
    "daily_total_limit": -1,
    "daily_total_used": 3,
    "daily_total_remaining": -1,
    "buckets": [
      {
        "id": "4C",
        "display_name": "4C · Gemini 4 Carbon",
        "limit": 25,
        "used": 1,
        "remaining": 24
      }
    ],
    "lifetime_total_limit": -1,
    "lifetime_total_used": 12,
    "expires_at": null,
    "status": "active",
    "save_payload": false
  }
}
```
> **UI 展示建议（`activation` 饭票续期卡片）**：
> - 当 `activation.required == true` 时：展示饭票有效倒计时（如 `剩余 6 天 12 小时`，或逾期时红色高亮 `饭票已待续期，当前酒馆调用已暂停`），并提供 **「🍚 一键续期饭票」** 按钮（调用 `POST /api/portal/activate`），同时注明 *“续期不会改变你的 API Key，无需修改酒馆配置”*。
> - 当 `activation.required == false`（管理员设周期为 `0`）时：隐藏续期倒计时或显示“长期有效”。

---

### 3. `GET /api/portal/status` —— 站点公告、`/v1` 地址与模型池健康度（已加门禁）
- **未登录 / 封禁 / 吊销**：返回 **HTTP `401`** `{"error": "authentication_required", "message": "请先使用 Discord 登录"}`。
- **已登录 (`200 OK`)**：保持原有字段不变：
  `{ "site_title", "site_announcement", "discord_guild_name", "discord_guild_invite_url", "public_base_url", "seconds_until_reset", "buckets": [{ "id", "display_name", "default_daily_limit", "health", "pool_remaining_pct" }] }`。

---

### 4. `POST /api/portal/activate` —— 一键续期饭票（含实时类脑身份复核）
- **鉴权**：需携带 `zy_portal_session` Cookie。
- **成功 (`200 OK`)**：
  ```json
  {
    "ok": true,
    "message": "饭票续期成功！有效期已刷新为 7 天。",
    "activation": {
      "required": true,
      "active": true,
      "cycle_days": 7,
      "activated_at": 1766073600.0,
      "activated_until": 1766678400.0,
      "remaining_seconds": 604800
    },
    "tier_id": "default",
    "tier_name": "公益默认档"
  }
  ```
- **身份失效 (`403`)**（如复核发现已退群或掉身份组，服务端同时清除登录 Cookie）：
  ```json
  {
    "ok": false,
    "error": "guild_revoked",
    "reason": "role_required",
    "message": "未检测到所需的社区验证身份组，饭票续期失败。"
  }
  ```

---

### 5. 其他门户接口与 OAuth 回调错误码
- **`POST /api/portal/rotate-key`**：保持不变（需已登录且状态有效，重置个人 `sk-egg-...` 密钥，不影响当日已用配额）。
- **`POST /api/portal/lookup-key`**：**已永久下线（返回 `410 Gone`）**，请 UI 移除免登录查额度输入框。
- **`GET /auth/discord/login?return_to=/portal`**：发起 OAuth2 授权（`scope=identify guilds.members.read`）。
- **`GET /auth/discord/callback`**：
  - 成功：`302` 跳转 `/portal?login=success`（或 `return_to`），自动激活满一个饭票周期。
  - 失败：`302` 跳转 `/portal?reason=<错误码>&error=<中文提示>`。标准 `reason` 枚举：
    - `discord_not_configured`：管理员尚未配置 Discord OAuth2
    - `oauth_cancelled`：用户取消了 Discord 授权
    - `invalid_oauth_state`：授权会话过期或重复提交，请重新点击登录
    - `rate_limited`：登录请求过于频繁，请稍后再试
    - `discord_token_exchange_failed` / `discord_api_error`：Discord 接口通信失败
    - `not_in_guild`：尚未加入目标社区服务器（类脑）
    - `guild_pending`：尚未完成服务器入群规则筛查（Membership Screening）
    - `guild_muted`：账号在社区服务器内正处于禁言处罚期
    - `role_required`：尚未获得指定的社区验证身份组（防未验证白号）
    - `role_blocked`：持有禁入/受限身份组
    - `account_banned`：已被本站管理员封禁
- **`POST /auth/discord/logout`**：清除 Cookie；若请求头 `Accept` 含 `application/json` 返回 `200 {"ok": true}`，否则 `302` 跳 `/portal`。

---

## 三、管理后台接口契约（面向 `gateway/zy/admin_zy_ui.py`）

### 1. 系统设置新增配置项（`GET / POST /__zy/admin/settings`）
在原有字段基础上新增以下键值：

| Key | 默认值 | 说明 |
| :--- | :--- | :--- |
| `gate_subtitle` | `"类脑社区专属公益酒馆反代 · 验证成员身份后即可开饭"` | 未登录大门副标题文案 |
| `discord_required_role_ids` | `""` | 必选身份组 Role ID（多个用逗号或换行分隔，满足其一即放行；留空表示在群内且过筛查即可） |
| `discord_blocked_role_ids` | `""` | 禁入身份组 Role ID（多个用逗号或换行分隔，命中任意一个即拒绝/吊销） |
| `portal_activation_days` | `"7"` | 饭票周期续期天数（整数，`"0"` 表示无需定期续期） |
| `discord_reverify_hours` | `"24"` | 后台静默复核群成员与身份组间隔（小时，`"0"` 表示仅登录/手动续期时复核） |
| `ua_filter_mode` | `"audit"` | `/v1` 客户端 UA 安全策略：`"off"` / `"audit"`（仅标记告警）/ `"denylist"`（拦截黑名单）/ `"allowlist"`（仅放行白名单） |
| `ua_denylist_patterns` | 预置常见二道贩子聚合器与脚本 UA（换行分隔） | 黑名单规则（不区分大小写子串，或 `re:` 前缀正则，`<empty>` 代表空 UA） |
| `ua_allowlist_patterns` | 预置酒馆 Node / 浏览器 UA（换行分隔） | 白名单规则（格式同上） |

---

### 2. Discord 社区成员扩展字段与操作
- **`GET /__zy/admin/keys-overview`** 中的 `discord_users[]` 每项新增：
  - `guild_status`: `"active"` | `"revoked"`
  - `revoke_reason`: `""` 或吊销原因（如 `"已退出服务器"` / `"缺少必选身份组"`）
  - `activated_at`: `float`
  - `activated_until`: `float`
  - `activation_active`: `bool`
  - `has_oauth_token`: `bool`（是否存有可用于静默复核的加密 Token；绝不返回 Token 内容）
  - `recent_uas`: `string[]`（最近调用 `/v1` 出现的最多 5 种客户端 `User-Agent`）
  - `recent_ips_count`: `int`（当日独立客户端 IP 数）
  - `ua_flag_count`: `int`（可疑 UA 累计命中次数）
  - `last_flagged_ua`: `string`（最近一次触发告警的 UA）
- **`PATCH /__zy/admin/discord-users/{discord_id}`** 新增可选操作字段：
  - `extend_activation: true`：管理员手动为该用户续满一个饭票周期并恢复 `guild_status="active"`
  - `clear_ua_flags: true`：清空该用户的可疑 UA 告警计数
  - `guild_status`: `"active"` | `"revoked"`
- **`POST /__zy/admin/discord-users/{discord_id}/reverify`**（新增）：
  - 立即使用服务端加密保存的 OAuth Token 向 Discord 发起一次实时群成员 + 身份组核验。
  - 返回 `200`: `{ "ok": true, "verified": bool, "message": "...", "user": { ... } }`。

---

### 3. `/v1` 模型安全与防贩子 UA 审计中心（新增，对标 S喵模型安全台）
- **`GET /__zy/admin/model-security`**
  ```json
  {
    "mode": "audit",
    "denylist_patterns": ["Go-http-client", "One-API", "New-API", "VoAPI", "python-requests", "python-httpx", "aiohttp", "curl/", "<empty>"],
    "allowlist_patterns": ["SillyTavern", "undici", "node-fetch", "Node", "Mozilla/5.0"],
    "observed_uas": [
      {
        "user_agent": "Go-http-client/1.1",
        "verdict": "flagged",
        "matched_rule": "Go-http-client",
        "request_count": 42,
        "distinct_users": 2,
        "last_seen": 1766073600.0
      }
    ],
    "flagged_users": [
      {
        "discord_id": "1234567890",
        "username": "scalper_01",
        "global_name": "某号贩",
        "is_banned": false,
        "guild_status": "active",
        "ua_flag_count": 15,
        "last_flagged_ua": "Go-http-client/1.1",
        "recent_uas": ["Go-http-client/1.1"],
        "recent_ips_count": 6
      }
    ]
  }
  ```
- **`POST /__zy/admin/model-security/policy`**
  - Body: `{ "mode"?: "off"|"audit"|"denylist"|"allowlist", "denylist_patterns"?: string[] | string, "allowlist_patterns"?: string[] | string }`
  - Resp: `{ "ok": true, "mode": "...", "denylist_patterns": [...], "allowlist_patterns": [...] }`
- **`POST /__zy/admin/model-security/quick-rule`**
  - 从观测列表一键加白/拉黑/移除某条 UA 规则：
  - Body: `{ "action": "allow" | "deny" | "remove_allow" | "remove_deny", "pattern": "Go-http-client/1.1" }`
  - Resp: `{ "ok": true, "denylist_patterns": [...], "allowlist_patterns": [...] }`
- **`POST /__zy/admin/model-security/users/{discord_id}/action`**
  - Body: `{ "action": "ban" | "unban" | "clear_flags" | "revoke_lease", "reason"?: "检测到接入 OneAPI 转发" }`
  - Resp: `{ "ok": true, "user": { ... } }`

---

### 4. 请求日志扩展字段（`GET /__zy/admin/logs`）
- `items[]` 每条记录新增：
  - `client_ua`: `string`
  - `client_ip`: `string`
  - `ua_flagged`: `bool`
