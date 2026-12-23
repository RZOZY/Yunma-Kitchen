"""Read-only fixtures for the admin sandbox. Never invoke the live draw or key lifecycle."""

from __future__ import annotations

import hashlib
import time
from collections import Counter
from datetime import timedelta
from html import escape
from urllib.parse import quote

from .lottery_engine import compute_applicant_weight, estimate_bucket_win_probabilities, simulate_single_candidate_prob
from .time_utils import bjt_now, next_pt_midnight_ts, pt_now, quota_clock

MOCK_PORTAL_SCENES = ("lobby", "won", "destroyed", "banned")
DEFAULT_MOCK_PRIMARY_ROLES = [
    {"role_id": rid, "name": name, "priority": priority, "access": access}
    for rid, name, priority, access in (
        ("1290637015821451315", "总管理", 10, "normal"),
        ("1511670629055725829", "权限", 20, "normal"),
        ("1337450755791261766", "管理组", 30, "normal"),
        ("1398946010947915776", "秘书组", 40, "normal"),
        ("1336732734508503163", "类脑记者", 50, "normal"),
        ("1383835973384802396", "类脑能工智人", 60, "normal"),
        ("1134611078203052122", "创作者", 70, "normal"),
        ("1383835063455842395", "社区建设者", 80, "normal"),
        ("1387480341400387708", "鉴赏家", 90, "normal"),
        ("1335363403870502912", "已验证", 100, "required"),
    )
]
MOCK_TAGLINE = "慢火温炖 · 类脑公益小锅饭"
# 192 x 96 lossless WebP of a steaming coffee cup. No image library needed at runtime.
MOCK_ANNOUNCEMENT_WEBP = (
    "data:image/webp;base64,"
    "UklGRqYBAABXRUJQVlA4TJoBAAAvv8AXAC+gkG0EyN9hYIdwAJ8KmbQN9a+mDmZp186pBYCAyV8ioihC"
    "WPf8R+7bqYJ0wgFArm03bqNMBWjahzh2ATluIIMK8IT+exEhAHSevfIiov8OHElymh5wX1hwJPgL/fNs"
    "fiavjkv53YkIlyJi+N1Bu4us2dQNRMSHuEgAcCnyu+LWCWy1e/PqeIuILDu/rg6xHM7gJBLOWJEczuAk"
    "EnZoKnkE5HR34EPptwTiJgYUnRMYxR3JDFDoUuEg8toZFiedyafpIvBGogEK1d9LIu+rGBQxa2qxYrAk"
    "w+Ejz1F1j0DzHa0hbKkf2ZKjYSagmtuRbsJANTquNy0rBHbAxh0RqQKQiIdUsZE7QBXO+bFyquNk+r7+"
    "ik4wigRHcB0POFEIjq9gM9LDllN43IE6G8POG71bsnV43gMxW0eZSWhkhVw4S0xoFvWow7nvz8G7OIVt"
    "GrPvPeF/R+KLPkX0jLRcFoYHyckl7kPUZIoajFGDOcqalHNqHVB8HSIOa3oIh+aM//1x3SaAihsU8KF3"
    "7qaE9wPrn8PTAw=="
)
_MOCK_KEY = "sk-egg-mock-sandbox-preview-0000"
_WEEK = 7 * 86400
_CARBON, _NEON, _PRO = _MODELS = ("pg-gemini-4-carbon", "pg-gemini-4-neon", "pg-gemini-3.1-pro-preview")
_NAMES = ("云朵", "栗子", "小满", "青柠", "山茶", "糯米", "薄荷", "小葵", "海盐", "阿橙", "松子", "白露")
_BANS = ("违规共享密钥", "多次触发客户端风控")
_PENALTIES = {7: 1, 8: 2, 9: 1}


def is_admin_mock_viewer(request, deps, store, user):
    return bool(store.mock_sandbox_enabled and ((user and user.get("is_admin")) or deps.admin_cookie_ok(request)))


def resolve_portal_mock_scene(request, store):
    scene = request.query_params.get("mock_scene")
    return scene if scene in MOCK_PORTAL_SCENES else store.mock_portal_scene


def markers(scene):
    return {"mock_sandbox": True, "mock_scene": scene}


def sandbox_settings(store, changes):
    if not isinstance(changes, dict):
        raise ValueError("请求必须为对象")
    if "enabled" in changes and not isinstance(changes["enabled"], bool):
        raise ValueError("enabled 必须为布尔值")
    if "scene" in changes and changes["scene"] not in MOCK_PORTAL_SCENES:
        raise ValueError("未知的沙盒场景")
    if "scene" in changes:
        store.mock_portal_scene = changes["scene"]
    if "enabled" in changes:
        store.mock_sandbox_enabled = changes["enabled"]
    return dict(ok=True, enabled=store.mock_sandbox_enabled, mock_sandbox=store.mock_sandbox_enabled,
                scene=store.mock_portal_scene, scenes=list(MOCK_PORTAL_SCENES))


def mock_svg_avatar(seed, label):
    palette = ("#475569", "#356561", "#825343", "#535578", "#79576a", "#526443")
    color = palette[sum(str(seed).encode()) % len(palette)]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
        f'<circle cx="32" cy="32" r="32" fill="{color}"/>'
        '<path d="M32 4 60 32 32 60 4 32Z" fill="white" opacity=".16"/>'
        '<text x="32" y="41" fill="white" text-anchor="middle" font-family="sans-serif" font-size="26">'
        f'{escape(str(label)[:1])}</text></svg>'
    )
    return "data:image/svg+xml;utf8," + quote(svg, safe="")


def build_mock_announcements():
    return [
        dict(id="mock-welcome", text="小锅饭刚刚出锅，愿你今天也能写出喜欢的故事。",
             mood_type="svg", mood_value="sparkle", image_webp="", enabled=True),
        dict(id="mock-cat", text="猫咪替你看着火，记得回来看看摇号结果。",
             mood_type="kaomoji", mood_value="(=^･ω･^=)", image_webp="", enabled=True),
        dict(id="mock-coffee", text="等开锅的间隙，喝杯咖啡歇一歇吧。",
             mood_type="svg", mood_value="coffee", image_webp=MOCK_ANNOUNCEMENT_WEBP, enabled=True),
    ]


def build_mock_announcements_payload(store):
    real = store.get_announcements()
    return dict(ok=True, **markers(store.mock_portal_scene),
                announcements=real if any(a.get("enabled", True) for a in real) else build_mock_announcements(),
                site_tagline=store.get_setting("site_tagline", "").strip() or MOCK_TAGLINE)


def _identity(i):
    name = _NAMES[i]
    return dict(discord_id=str(900000000000000000 + i), username=f"mock_{i:02d}", global_name=name,
                avatar="", avatar_url=mock_svg_avatar(i, name))


def _grant(bucket_id=_CARBON):
    return dict(bucket_id=bucket_id, granted_quota=25, used_valid=7, remaining=18)


def _members(store, roles):
    now = time.time()
    # The member panel preselects the required role. Include a member of each state there.
    required = next((r for r in roles if r["access"] == "required"), None)
    others = [r for r in roles if r != required] or roles
    index = 0
    for i in range(len(_NAMES)):
        if required and i in (6, 9, 11):
            role = required
        else:
            role = others[index % len(others)]
            index += 1
        banned = i >= 10
        stacks = _PENALTIES.get(i, 0)
        reason = _BANS[i - 10] if banned else ""
        grant = _grant() if i == 9 or (i == 0 and store.mock_portal_scene in ("won", "destroyed")) else None
        destroyed = i == 0 and store.mock_portal_scene == "destroyed"
        user = dict(
            **_identity(i), primary_role=dict(role_id=role["role_id"], name=role["name"]),
            activated_until=now + _WEEK, is_banned=banned, ban_reason=reason,
            banned_at=now - 3600 if banned else 0, ban_expires_at=now - 3600 + _WEEK if banned else 0,
            ban_count=i - 9 if banned else 0, penalty_stacks=stacks, code_strike_count=stacks,
            last_code_strike_at=now - 2400 if stacks else 0, ua_flag_count=stacks,
            last_risk_reason="异常客户端连续请求" if stacks else "",
            key_id=f"mock-key-{i:04d}", key_enabled=not (banned or destroyed), key_destroyed=destroyed,
            key_preview="已销毁（空窗保护中）" if destroyed else f"sk-egg-****{i:04d}",
            save_payload=False, today_used=grant["used_valid"] if grant else 0, active_grant=grant,
        )
        user["user_state"] = store.compute_user_state(user)
        yield user


def build_mock_keys_overview(store, state="all", role_id="", q=""):
    roles = store.primary_roles() or [r.copy() for r in DEFAULT_MOCK_PRIMARY_ROLES]
    users = list(_members(store, roles))
    counts = Counter(u["user_state"] for u in users)
    q, role_id = q.strip().casefold(), role_id.strip()
    filtered = []
    for u in users:
        if state != "all" and u["user_state"] != state:
            continue
        if role_id and u["primary_role"]["role_id"] != role_id:
            continue
        if q.isdecimal():
            if q != u["discord_id"]:
                continue
        elif q and not any(q in u[k].casefold() for k in ("username", "global_name")):
            continue
        filtered.append(u)
    return dict(**markers(store.mock_portal_scene), buckets=store.list_buckets(), primary_roles=roles,
                counts={"all": len(users), "normal": counts.get("normal", 0),
                        "risk": counts.get("risk", 0), "banned": counts.get("banned", 0)},
                discord_users=filtered)


def build_mock_appeals(store, status="all"):
    now = time.time()
    items = []
    for idx, (i, kind, result) in enumerate((
        (10, "ban", "pending"), (7, "penalty", "pending"),
        (3, "ban", "approved"), (8, "penalty", "rejected"),
    ), 1):
        if status and status != "all" and status != result:
            continue
        ban = kind == "ban"
        stacks = _PENALTIES.get(i, 0)
        items.append(dict(
            **_identity(i), id=idx, appeal_type=kind, status=result,
            ban_reason_snapshot=(_BANS[0] if i == 10 else _BANS[1]) if ban else "",
            stacks_at_submit=stacks, current_stacks=stacks,
            frozen_at_submit=False, current_frozen=False, events_snapshot=[],
            user_reason="更换网络后出现异常，请帮忙复核。" if ban else "临时断网未用完配额，申请减免。",
            admin_reply={"approved": "已复核解封", "rejected": "维持原判"}.get(result, ""),
            created_at=now - idx * 900, resolved_at=0 if result == "pending" else now - 600,
        ))
    return dict(ok=True, items=items, **markers(store.mock_portal_scene))


def build_mock_model_security(store):
    users = build_mock_keys_overview(store)["discord_users"]
    flagged = [dict(u, guild_status="active", last_flagged_ua="ExampleBot/1.0", recent_ips_count=4,
                    recent_uas=["ExampleBot/1.0"], application_frozen=False, freeze_reason="")
               for u in users if u["ua_flag_count"]]
    observed = [
        dict(user_agent=ua, verdict=verdict, matched_rule=rule, request_count=n, flagged_count=flags,
             distinct_users=3, last_seen=time.time() - 60)
        for ua, verdict, rule, n, flags in (
            ("SillyTavern/1.12", "allowed", "", 21, 0), ("ExampleBot/1.0", "flagged", "ExampleBot", 4, 4),
        )
    ]
    return dict(**markers(store.mock_portal_scene), **store.get_ua_security_policy(), observed_uas=observed,
                flagged_users=flagged, **store.ban_summary(users), penalized_users=flagged,
                pending_appeals=build_mock_appeals(store, "pending")["items"])


def _calls(now, days):
    """Newest first, spaced within each PT day even just after the reset."""
    local = pt_now(now)
    for offset in range(days):
        day = local - timedelta(days=offset)
        start = day.replace(hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=1)).timestamp() if offset else now
        step = min((end - start.timestamp()) / 25, 1800)
        for i in range(24):
            code = {4: 429, 11: 403, 18: 429}.get(i, 200)
            model = _MODELS[i % 3]
            prompt, completion = (350 + 41 * i, 120 + 17 * i) if code == 200 else (0, 0)
            yield dict(
                id=10000 - offset * 24 - i, ts=end - step * (i + 1), pt_date=day.date().isoformat(),
                protocol="openai" if i % 2 else "gemini", model=model, bucket_id=model, status_code=code,
                duration_ms=2100 + 321 * i if code == 200 else 85, is_stream=i % 4 != 0,
                is_cache=code == 200 and i % 5 == 0, prompt_tokens=prompt, completion_tokens=completion,
                total_tokens=prompt + completion, error_type={429: "rate_limit", 403: "forbidden"}.get(code, ""),
                error_message={429: "请求过于频繁", 403: "客户端访问受限"}.get(code, ""),
            )


def build_mock_dashboard_summary():
    now = time.time()
    usage = {bid: dict(success=0, error=0) for bid in _MODELS}
    for call in _calls(now, 1):
        usage[call["model"]]["success" if call["status_code"] == 200 else "error"] += 1
    return dict(
        **quota_clock(now), discord_users_total=12, discord_users_banned=2, discord_users_revoked=0,
        discord_users_ua_flagged=3, discord_users_frozen=0, pending_appeals=2, keys_total=12, keys_active=10,
        today_success=sum(v["success"] for v in usage.values()), today_errors=sum(v["error"] for v in usage.values()),
        today_by_bucket=usage,
    )


def _matches_status(code, status):
    if status in ("ok", "success"):
        return 200 <= code < 400
    if status in ("err", "error", "failure"):
        return code >= 400
    return status in ("", "all", str(code))


def build_mock_admin_logs(store, limit=120, model="", status="all", member="", search="", pt_date=""):
    now = time.time()
    today = pt_now(now).date().isoformat()
    limit = max(1, min(limit, 500))
    terms = [term.strip().casefold() for term in (member, search) if term.strip()]
    users = [_identity(i) for i in range(10)]
    items, groups = [], {}
    for i, row in enumerate(_calls(now, 8)):
        day = row["pt_date"]
        if model and row["model"] != model:
            continue
        if not _matches_status(row["status_code"], status.strip().lower()):
            continue
        idx = i % 24 % len(users)
        user = users[idx]
        row.update(**user, key_name=user["global_name"], key_id=f"mock-key-{idx:04d}",
                   display_name=user["global_name"], upstream_account=f"mock-pool-{idx % 3 + 1}",
                   client_ip=f"192.0.2.{idx + 1}", client_ua="ExampleBot/1.0" if idx >= 7 else "SillyTavern/1.12",
                   ua_flagged=idx >= 7, has_payload=False)
        fields = ("discord_id", "username", "global_name", "model", "error_type", "error_message",
                  "upstream_account", "client_ua", "status_code", "protocol")
        if not all(any(term in str(row[k]).casefold() for k in fields) for term in terms):
            continue
        group = groups.setdefault(day, dict(pt_date=day, total=0, ok=0, err=0))
        group["total"] += 1
        group["ok" if row["status_code"] == 200 else "err"] += 1
        if day == (pt_date or today) and len(items) < limit:
            items.append(row)
    return dict(ok=True, **markers(store.mock_portal_scene), items=items, today_date=today,
                daily_groups=list(groups.values()))


def build_mock_portal_records(scene, query, limit=80):
    now = time.time()
    today = pt_now(now).date()
    period = query.get("range", "current_cycle")
    status = query.get("status", "all")
    protocol, model = query.get("protocol", ""), query.get("model", "")
    search = query.get("q", "").strip().casefold()
    if period not in ("current_cycle", "previous_cycle", "last_24h", "all"):
        raise ValueError("无效的用户或查询范围")
    if status not in ("all", "success", "failure", "ok", "err") or protocol not in ("", "openai", "gemini"):
        raise ValueError("无效的状态或协议")
    rows = []
    counts = dict(all=0, success=0, failure=0)
    models = Counter()
    fields = ("model", "protocol", "error_type", "error_message", "status_code")
    for row in _calls(now, 8 if period == "all" else 2):
        if period == "last_24h" and row["ts"] < now - 86400:
            continue
        if period in ("current_cycle", "previous_cycle"):
            day = today - timedelta(days=1) if period == "previous_cycle" else today
            if row["pt_date"] != day.isoformat():
                continue
        if (protocol and row["protocol"] != protocol) or (model and row["model"] != model):
            continue
        if search and not any(search in str(row[k]).casefold() for k in fields):
            continue
        ok = row["status_code"] == 200
        counts["all"] += 1
        counts["success" if ok else "failure"] += 1
        models[row["model"]] += 1
        if _matches_status(row["status_code"], status):
            row.update(ok=ok, tps=round(1000 * row["completion_tokens"] / row["duration_ms"], 2))
            rows.append(row)
    total = len(rows)
    successes = sum(r["ok"] for r in rows)
    tokens = {k: sum(r[k] for r in rows) for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
    stats = dict(**tokens, total_calls=total, success_calls=successes, failure_calls=total - successes,
                 avg_duration_ms=round(sum(r["duration_ms"] for r in rows) / max(total, 1), 2),
                 avg_tps=round(1000 * tokens["completion_tokens"] /
                               max(1, sum(r["duration_ms"] for r in rows if r["completion_tokens"])), 2),
                 success_rate_pct=round(100 * successes / max(total, 1), 2), cache_hits=sum(r["is_cache"] for r in rows))
    history = []
    if scene != "banned":
        won = scene in ("won", "destroyed")
        history.append(dict(id=1, ts=now - 600, pt_date=today.isoformat(), window_idx=1 if won else 2,
                            bucket_id=_CARBON, requested_quota=25 if won else 20, granted_quota=25 if won else 0,
                            status="won" if won else "pending", note="", created_at=now - 900, updated_at=now - 600,
                            used_valid=7 if won else 0, returned_quota=0, grant_status="active" if won else None))
    return dict(ok=True, **markers(scene), pt_date=today.isoformat(), range=period, counts=counts,
                models=[dict(model=k, count=v) for k, v in models.most_common()], stats=stats,
                records=rows[:max(1, min(limit, 300))], lottery_history=history)


def _windows(now, grants):
    windows = []
    for idx, state in enumerate(("closed", "open", "upcoming", "upcoming"), 1):
        start = now - 600 + (idx - 2) * 4 * 3600
        end = start + 1800
        seed = hashlib.sha256(f"sandbox-pot-{idx}".encode()).hexdigest()
        summary = {}
        if idx == 1:
            for bid in _MODELS:
                wins = [g for g in grants if g["bucket_id"] == bid]
                granted = sum(g["granted_quota"] for g in wins)
                summary[bid] = dict(pool_available=100, applicants=len(wins), winners=len(wins),
                                    granted_sum=granted, rolled_over=100 - granted)
        windows.append(dict(
            window_idx=idx, label_bjt=bjt_now(start).strftime("%H:%M"), is_bonus=False,
            start_ts=start, end_ts=end, state=state, settled=idx == 1, summary=summary,
            seed_hash=hashlib.sha256(seed.encode()).hexdigest(), server_seed=seed if idx == 1 else None,
            remaining_seconds=int(end - now) if idx == 2 else 0, seconds_until_open=max(0, int(start - now)),
        ))
    return windows


def _weight(quota, stacks=0):
    return round(compute_applicant_weight(requested_quota=quota, min_claim=10, penalty_stacks=stacks), 6)


def _lottery(store, scene, now):
    """One set of entrants feeds the admin list, pool counters, portal and arena."""
    won = scene in ("won", "destroyed")
    apps, grants = [], []
    for i in range(10):
        if i == 0 and scene == "banned":
            continue
        winner = i == 9 or (i == 0 and won)
        bid = {7: _NEON, 8: _PRO}.get(i, _CARBON)
        stacks = _PENALTIES.get(i, 0)
        quota = 25 if winner else 20
        weight = _weight(quota, stacks)
        entry = dict(**_identity(i), id=i + 1, window_idx=1 if winner else 2, bucket_id=bid,
                     granted_quota=quota if winner else 0, updated_at=now - (13200 if winner else 120 + i))
        apps.append(dict(**entry, penalty_stacks=stacks, requested_quota=quota, weight_preview=weight,
                         final_weight=weight if winner else 0, status="won" if winner else "pending"))
        if winner:
            grants.append(dict(**entry, used_valid=7, returned_quota=0, returned_eligible=0,
                               junk_strikes=0, status="active"))
    apps.sort(key=lambda a: a["updated_at"], reverse=True)
    windows = _windows(now, grants)
    pools = []
    for bid, available in zip(_MODELS, (100, 240, 180)):
        pending = [a for a in apps if a["bucket_id"] == bid and a["status"] == "pending"]
        requested = sum(a["requested_quota"] for a in pending)
        used = windows[0]["summary"][bid]["granted_sum"]
        pools.append(dict(
            id=bid, display_name=bid, min_claim=10, max_claim=30, effective_max_claim=30,
            raw_upstream_cap=1600, raw_daily_pool=1600, manual_reserved=0, manual_reserved_quota=0, daily_pool_remaining=1200 - used,
            block_reason="open", daily_pool_total=1200, window_base_share=available,
            rollover_from_prev=0, window_pool_available=available, applicants_count=len(pending),
            requested_sum=requested, demand_ratio=round(requested / available, 2), can_apply=True,
        ))
    config = dict(store.get_lottery_config(), enabled=True, window_minutes=30,
                  window_times_bjt=",".join(w["label_bjt"] for w in windows))
    state = dict(**markers(scene), **quota_clock(now), server_now=now, lottery_mode_enabled=True,
                 config=config, current_open_window=windows[1], next_window=windows[2], target_pool_window_idx=2,
                 has_later_window_today=True, windows=windows, pools=pools, my_status=None)
    return state, apps, grants


def build_mock_lottery_activity(store):
    state, apps, grants = _lottery(store, store.mock_portal_scene, time.time())
    return dict(**state, today_applications=apps, today_grants=grants)


def build_mock_portal_lottery(store, scene, now=None):
    state, apps, _ = _lottery(store, scene, time.time() if now is None else now)
    win = state["windows"][0]
    grant = notice = application = None
    history = []
    if scene in ("won", "destroyed"):
        grant = dict(**_grant(), id=1, window_idx=1, display_name=_CARBON, easter_egg_quota=0,
                     junk_strikes=0, early_return_exempt=True)
        notice = dict(**grant, label_bjt=win["label_bjt"], settled_at=win["end_ts"])
        history = [dict(a, display_name=_CARBON, note="") for a in apps if a["id"] == 1]
    elif scene == "lobby":
        application = dict(window_idx=2, bucket_id=_CARBON, display_name=_CARBON, requested_quota=20,
                           weight_preview=_weight(20), updated_at=state["server_now"] - 120)
    state["my_status"] = dict(
        penalty_stacks=0, application_frozen=False, freeze_reason="", daily_loss_streak=0,
        user_weight_multiplier=1.0, latest_win_notice=notice, active_grant=grant, current_application=application,
        today_history=history, recent_penalties=[], appeals=[],
    )
    return state


def build_mock_arena(store, scene, sim_bucket="", sim_quota=0):
    now = time.time()
    state, apps, _ = _lottery(store, scene, now)
    viewer = _identity(0)["discord_id"]
    mine = dict(applied=False, bucket_id="", bucket_name="", requested_quota=0, weight=0.0,
                win_prob_pct=0.0, pity_multiplier_effective=1.0, daily_loss_streak=0, penalty_stacks=0)
    band = dict(active=False, bucket_id="", my_win_probability=0.0, total_in_band=0, hidden_by_crowd=False, rivals=[])
    simulation = None
    for pool in state["pools"]:
        bid = pool["id"]
        avail = pool["window_pool_available"]
        minimum, maximum = pool["min_claim"], pool["effective_max_claim"]
        candidates = [dict(a, weight=a["weight_preview"]) for a in apps
                      if a["status"] == "pending" and a["bucket_id"] == bid]
        if scene == "lobby" and bid == _CARBON:
            odds = estimate_bucket_win_probabilities(avail, candidates)
            prob = odds[viewer]
            mine.update(applied=True, bucket_id=bid, bucket_name=bid, requested_quota=20,
                        weight=_weight(20), win_prob_pct=prob)
            rivals = [
                dict(display_name=a["global_name"], avatar_url=a["avatar_url"],
                     requested_quota=a["requested_quota"], win_probability=odds[a["discord_id"]])
                for a in candidates if a["discord_id"] != viewer and abs(odds[a["discord_id"]] - prob) <= 10
            ]
            rivals.sort(key=lambda r: abs(r["win_probability"] - prob))
            band.update(active=True, bucket_id=bid, my_win_probability=prob, total_in_band=len(rivals), rivals=rivals)

        def preview(quota):
            return simulate_single_candidate_prob(avail, candidates, viewer_did=viewer,
                                                  sim_quota=quota, sim_weight=_weight(quota))

        pool.update(pool_available=avail, total_requested=pool["requested_sum"], crowding_ratio=pool["demand_ratio"],
                    entry_prob_at_min_pct=preview(minimum), entry_prob_at_mid_pct=preview((minimum + maximum) // 2),
                    can_apply=scene == "lobby")
        if sim_bucket == bid and sim_quota > 0:
            valid = minimum <= sim_quota <= maximum
            simulation = dict(bucket_id=bid, bucket_name=bid, requested_quota=sim_quota, valid=valid,
                              weight=_weight(sim_quota) if valid else 0, win_prob_pct=preview(sim_quota) if valid else 0)
    return dict(ok=True, **markers(scene), **quota_clock(now), window_open=True, window=state["current_open_window"],
                pools=state["pools"], my_application=mine if mine["applied"] else None, my_state=mine,
                simulation=simulation, sim_win_prob_pct=simulation["win_prob_pct"] if simulation else None, peer_band=band)


def build_mock_portal_status(store, scene, site, public_origin):
    buckets = [dict(id=bid, display_name=bid, default_daily_limit=25, health="ok", pool_remaining_pct=95 - i * 10)
               for i, bid in enumerate(_MODELS)]
    return dict(**quota_clock(), **site, **markers(scene), public_base_url=public_origin, buckets=buckets,
                discord_guild_name=store.get_setting("discord_guild_name", "类脑ΟΔΥΣΣΕΙΑ"), discord_guild_invite_url="")


def mock_portal_key(scene):
    if scene == "destroyed":
        return dict(destroyed=True, enabled=False, key_value="", key_preview="已销毁（空窗保护中）", save_payload=False)
    return dict(destroyed=False, enabled=True, key_value=_MOCK_KEY, key_preview="sk-egg-****0000", save_payload=False)


def _ban_info(banned, now):
    start = now - 3600 if banned else 0
    end = start + _WEEK if banned else 0
    return dict(is_banned=banned, ban_reason=_BANS[0] if banned else "", banned_at=start, ban_expires_at=end,
                appeal_deadline_at=end, remaining_seconds=max(0, int(end - now)), ban_count=int(banned),
                permanent=False, active_appeal=None)


def build_mock_portal_me(store, scene):
    now = time.time()
    banned = scene == "banned"
    user = dict(**_identity(0), is_admin=True, is_banned=banned, user_state="banned" if banned else "normal",
                penalty_stacks=0)
    result = dict(logged_in=True, **markers(scene), user=user, user_state=user["user_state"], ban_info=_ban_info(banned, now))
    if banned:
        return result
    roles = store.primary_roles() or DEFAULT_MOCK_PRIMARY_ROLES
    user.update(guild_id="900000000000000100", guild_verified_at=now, guild_status="active",
                roles=[roles[0]["role_id"]], tier_id="default", tier_name="社区成员",
                application_frozen=False, freeze_reason="", daily_loss_streak=0)
    activation = dict(required=True, active=True, cycle_days=7, activated_at=now,
                      activated_until=now + _WEEK, remaining_seconds=_WEEK)
    lottery = build_mock_portal_lottery(store, scene, now)
    grant = lottery["my_status"]["active_grant"]
    buckets = []
    for bid in _MODELS:
        claimed = bool(grant and bid == grant["bucket_id"])
        buckets.append(dict(id=bid, display_name=bid, claimed=claimed,
                            limit=grant["granted_quota"] if claimed else 0, used=grant["used_valid"] if claimed else 0,
                            remaining=grant["remaining"] if claimed else 0))
    key = mock_portal_key(scene)
    quota = dict(**quota_clock(now), next_reset_ts=next_pt_midnight_ts(now), tier_id=user["tier_id"],
                 tier_name=user["tier_name"], rpm_limit=15, daily_total_limit=buckets[0]["limit"],
                 daily_total_used=buckets[0]["used"], daily_total_remaining=buckets[0]["remaining"],
                 buckets=buckets, lifetime_total_limit=-1, lifetime_total_used=67, expires_at=None,
                 status="active" if key["enabled"] else "disabled", save_payload=False)
    return dict(**result, activation=activation, key=key, quota=quota, lottery=lottery)


def mock_portal_action(store, scene, action):
    """Rehearse an action against a fresh snapshot, without changing the selected scenario."""
    result = dict(ok=True, **markers(scene), message="假人沙盒演练成功（零写库保护中）")
    if action == "appeal":
        result.update(appeal_id=1, appeal_type="ban" if scene == "banned" else "penalty")
        if scene == "banned":
            info = _ban_info(True, time.time())
            info["active_appeal"] = dict(id=1, status="pending", created_at=time.time(), appeal_type="ban")
            return dict(**result, ban_info=info)
    lottery = build_mock_portal_lottery(store, scene)
    mine = lottery["my_status"]
    if action == "cancel":
        mine["current_application"] = None
    elif action == "release":
        result.update(returned=(mine["active_grant"] or {}).get("remaining", 0), exempt=True)
        mine["active_grant"] = None
    elif action == "apply":
        result.update(mine["current_application"] or {})
    return dict(**result, lottery=lottery)
