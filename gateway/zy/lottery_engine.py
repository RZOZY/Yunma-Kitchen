"""Four-Window Weighted Lottery, Pool Rollover, Waste Audit & Stateless Anti-Junk Engine.

Core mechanics for 雲妈小锅饭:
1. Daily Reset Anchor: US Pacific Time 00:00 (`pt_date`), aligned with Google AI Studio daily quota refresh.
2. Four Daily Application Windows (Beijing Time `Asia/Shanghai`, default `16:00, 20:00, 00:00, 10:00`,
   each open for `30` minutes by default, admin-adjustable).
3. Equal 4-way base split of each model's daily pool + 100% automatic rollover of unclaimed shares and
   early-returned unused shares into subsequent windows of the same `pt_date`.
4. Verifiable Fair Weighted Without-Replacement Draw (Efraimidis-Spirakis in log-space) at window close:
       W_u = (Q_min / q_u)^alpha * (pity_mult ^ daily_loss_streak) * (penalty_factor ^ penalty_stacks)
   - Higher requested quota `q_u` -> lower win weight; `Q_min` blocks multi-account 1-call high-win abuse.
   - Full-grant guarantee: winners receive their full `q_u`; if remaining pool `< q_u`, skip to smaller
     applicants behind them; unallocated remainder rolls into the next window.
5. Reputation & Penalty DEBUFF System:
   - `penalty_stacks` >= 3 freezes application eligibility until appeal resolution.
   - Midnight PT waste audit: 0 usage -> +2 stacks; waste > 40% -> +1 stack; good fulfillment (<= 40% waste) -> -1 stack.
   - Early return exemption ONLY when returned while at least one subsequent window remains on the same `pt_date`.
   - Zero-disk-storage in-memory junk detector catches meaningless short/repeated quota-burning requests.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import random
from functools import lru_cache
import struct
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .time_utils import get_pacific_tz, pt_now

BJT_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

DEFAULT_WINDOW_TIMES_BJT = "16:00,20:00,00:00,10:00"
DEFAULT_WINDOW_MINUTES = 30
DEFAULT_POOL_SAFETY_RATIO = 0.85
DEFAULT_WEIGHT_ALPHA = 1.2
DEFAULT_PITY_MULTIPLIER = 1.25
DEFAULT_PENALTY_FACTOR = 0.5
FREEZE_PENALTY_STACKS = 3
WASTE_THRESHOLD_RATIO = 0.40
JUNK_STRIKE_LIMIT = 4

# Fallback daily pools per 1:1 GGGateway pg-* entry when upstream Google account matrix is unreachable / empty
DEFAULT_FALLBACK_DAILY_POOLS: dict[str, int] = {
    "pg-gemini-4-carbon": 120,
    "pg-gemini-4-neon": 120,
    "pg-gemini-3.1-pro-preview": 120,
    "pg-gemini-4-hydrogen": 200,
    "pg-gemini-helium": 200,
    "pg-gemini-3.8-flash": 200,
    "pg-gemini-3.6-flash": 200,
    "pg-gemini-3-flash-preview": 200,
    "pg-gemini-3.5-flash-lite": 240,
    "pg-gemini-3.1-flash-lite": 240,
}


@dataclass(frozen=True)
class WindowSlot:
    pt_date: str
    window_idx: int  # 1..N (chronological within the PT day)
    label_bjt: str   # e.g. "16:00"
    start_ts: float
    end_ts: float

    def state_at(self, ts: float) -> str:
        if ts < self.start_ts:
            return "upcoming"
        if ts < self.end_ts:
            return "open"
        return "closed"


@dataclass(frozen=True)
class JunkCheckResult:
    is_junk_strike: bool
    reason: str = ""
    msg_hash: str = ""


def parse_window_times_bjt(raw: str | None) -> list[tuple[int, int]]:
    """Parse comma-separated `HH:MM` Beijing Time schedule (defaults to 4 daily windows)."""
    text = (raw or DEFAULT_WINDOW_TIMES_BJT).strip()
    out: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for token in text.replace("，", ",").replace("\n", ",").split(","):
        part = token.strip()
        if ":" not in part:
            continue
        hh_s, mm_s = part.split(":", 1)
        try:
            hh = int(hh_s.strip())
            mm = int(mm_s.strip())
        except ValueError:
            continue
        if 0 <= hh <= 23 and 0 <= mm <= 59 and (hh, mm) not in seen:
            seen.add((hh, mm))
            out.append((hh, mm))
    if not out:
        return [(16, 0), (20, 0), (0, 0), (10, 0)]
    return out[:8]


def pt_day_bounds(pt_date_str: str) -> tuple[float, float]:
    """Return `(start_ts, end_ts)` Unix timestamps for a `YYYY-MM-DD` Pacific Time quota day."""
    year, month, day = (int(x) for x in pt_date_str.split("-", 2))
    pt_tz = get_pacific_tz()
    start_dt = datetime(year, month, day, 0, 0, 0, tzinfo=pt_tz)
    next_d = start_dt.date() + timedelta(days=1)
    end_dt = datetime(next_d.year, next_d.month, next_d.day, 0, 0, 0, tzinfo=pt_tz)
    return start_dt.timestamp(), end_dt.timestamp()


def build_daily_schedule(
    *,
    ts: float | None = None,
    pt_date_str: str | None = None,
    window_times_raw: str | None = None,
    window_minutes: int = DEFAULT_WINDOW_MINUTES,
) -> tuple[str, float, float, list[WindowSlot]]:
    """Build the ordered Beijing-Time application windows inside a Pacific-Time quota day.

    Returns `(pt_date, pt_start_ts, pt_end_ts, slots)`.
    """
    now = time.time() if ts is None else float(ts)
    day_key = pt_date_str or pt_now(now).strftime("%Y-%m-%d")
    pt_start_ts, pt_end_ts = pt_day_bounds(day_key)
    hm_list = parse_window_times_bjt(window_times_raw)
    dur_sec = max(60.0, min(float(window_minutes), 360.0) * 60.0)

    bjt_start_date = datetime.fromtimestamp(pt_start_ts, tz=BJT_TZ).date()
    candidate_starts: list[tuple[float, str]] = []
    for day_offset in (-1, 0, 1, 2):
        d = bjt_start_date + timedelta(days=day_offset)
        for hh, mm in hm_list:
            cand_dt = datetime(d.year, d.month, d.day, hh, mm, 0, tzinfo=BJT_TZ)
            cand_ts = cand_dt.timestamp()
            if pt_start_ts <= cand_ts < pt_end_ts:
                candidate_starts.append((cand_ts, f"{hh:02d}:{mm:02d}"))

    candidate_starts.sort(key=lambda item: item[0])
    # Deduplicate identical timestamps
    unique_starts: list[tuple[float, str]] = []
    for c_ts, lbl in candidate_starts:
        if not unique_starts or abs(c_ts - unique_starts[-1][0]) >= 60.0:
            unique_starts.append((c_ts, lbl))

    slots: list[WindowSlot] = []
    for idx, (s_ts, lbl) in enumerate(unique_starts):
        next_boundary = unique_starts[idx + 1][0] if (idx + 1) < len(unique_starts) else pt_end_ts
        e_ts = min(s_ts + dur_sec, next_boundary)
        slots.append(
            WindowSlot(
                pt_date=day_key,
                window_idx=idx + 1,
                label_bjt=lbl,
                start_ts=s_ts,
                end_ts=e_ts,
            )
        )
    return day_key, pt_start_ts, pt_end_ts, slots


def split_daily_pool(
    total_daily_pool: int,
    num_windows: int = 4,
    *,
    min_window_floor: int = 0,
) -> list[int]:
    """Split a model's daily pool across ``num_windows`` with optional smart small-pool floor.

    - When ``total_daily_pool >= min_window_floor * num_windows`` (or ``min_window_floor <= 0``),
      splits evenly across all windows, placing any remainder in later windows (e.g. ``102 -> [25, 25, 26, 26]``).
    - Small-pool smart floor: when ``0 < total_daily_pool < min_window_floor * num_windows``,
      front-loads each window up to ``min_window_floor`` (usually ``max_claim``) until the daily pool
      is exhausted (e.g. ``42`` with ``floor=30 -> [30, 12, 0, 0]``). Any unclaimed quota automatically
      rolls over 100% into subsequent windows via cumulative unlocking!
    """
    k = max(1, int(num_windows))
    tot = max(0, int(total_daily_pool))
    floor = max(0, int(min_window_floor))
    if floor > 0 and 0 < tot < (floor * k):
        shares: list[int] = []
        rem_pool = tot
        for _ in range(k):
            chunk = min(rem_pool, floor)
            shares.append(chunk)
            rem_pool -= chunk
        return shares

    base = tot // k
    rem = tot % k
    return [base + (1 if i >= (k - rem) else 0) for i in range(k)]


def cumulative_unlocked_pool(
    total_daily_pool: int,
    window_idx: int,
    num_windows: int = 4,
    *,
    min_window_floor: int = 0,
) -> int:
    shares = split_daily_pool(total_daily_pool, num_windows, min_window_floor=min_window_floor)
    upto = max(0, min(int(window_idx), len(shares)))
    return sum(shares[:upto])


def compute_applicant_weight(
    *,
    requested_quota: int,
    min_claim: int,
    alpha: float = DEFAULT_WEIGHT_ALPHA,
    loss_streak: int = 0,
    pity_multiplier: float = DEFAULT_PITY_MULTIPLIER,
    penalty_stacks: int = 0,
    penalty_factor: float = DEFAULT_PENALTY_FACTOR,
) -> float:
    """Compute final lottery draw weight for a candidate.

    W_u = (Q_min / q_u)^alpha * (pity_multiplier ^ loss_streak) * (penalty_factor ^ penalty_stacks)
    """
    q_min = max(1, int(min_claim))
    q_req = max(q_min, int(requested_quota))
    base_w = (float(q_min) / float(q_req)) ** max(0.1, float(alpha))
    pity_w = max(1.0, float(pity_multiplier)) ** max(0, min(int(loss_streak), 10))
    debuff_w = min(1.0, max(0.01, float(penalty_factor))) ** max(0, int(penalty_stacks))
    return max(1e-6, base_w * pity_w * debuff_w)


@lru_cache(maxsize=256)
def _estimate_draw(pool, eligible, rounds, seed):
    # Only immutable inputs/results are cached. No draw secrets or shared random state.
    rand = random.Random(seed).random
    wins = [0] * len(eligible)
    for _ in range(rounds):
        ranked = sorted(((math.log(rand() or 1e-12) / weight, idx, quota)
                         for idx, (quota, weight) in enumerate(eligible)), reverse=True)
        remaining = pool
        for _, idx, quota in ranked:
            if remaining >= quota:
                remaining -= quota
                wins[idx] += 1
                if not remaining:
                    break
    return tuple(round(n * 100.0 / rounds, 1) for n in wins)


def estimate_bucket_win_probabilities(pool_available: int, applicants: list[dict[str, Any]], *,
                                      rounds: int = 400, seed_material: str = "arena") -> dict[str, float]:
    """Estimate full-grant odds with the same log-score ordering and skip-if-too-large rule as the draw."""
    result = {str(a["discord_id"]): 0.0 for a in applicants}
    if not applicants or pool_available <= 0:
        return result
    ids, entries = [], []
    for a in applicants:
        quota = int(a["requested_quota"])
        if 0 < quota <= pool_available:
            ids.append(str(a["discord_id"]))
            entries.append((quota, max(1e-6, float(a["weight"]))))
    if sum(q for q, _ in entries) <= pool_available:
        result.update(dict.fromkeys(ids, 100.0))
    else:
        result.update(zip(ids, _estimate_draw(pool_available, tuple(entries), max(1, int(rounds)), seed_material)))
    return result


def simulate_single_candidate_prob(pool_available: int, existing_applicants: list[dict[str, Any]], *,
                                   viewer_did: str, sim_quota: int, sim_weight: float, rounds: int = 300) -> float:
    did = str(viewer_did)
    candidates = [a for a in existing_applicants if str(a["discord_id"]) != did]
    candidates.append({"discord_id": did, "requested_quota": sim_quota, "weight": sim_weight})
    return estimate_bucket_win_probabilities(pool_available, candidates, rounds=rounds)[did]


def title_badge(won_count, lost_count, win_streak, loss_streak, win_rate_pct):
    if win_streak >= 3:
        return {"kind": "lucky", "label": f"欧皇 · {win_streak}连中"}
    if win_streak == 2:
        return {"kind": "lucky_minor", "label": "小欧皇 · 2连中"}
    if loss_streak >= 3:
        return {"kind": "unlucky", "label": f"非酋 · {loss_streak}连黑"}
    if loss_streak == 2:
        return {"kind": "unlucky_minor", "label": "小非酋 · 2连黑"}
    if won_count >= 5 and win_rate_pct >= 60:
        return {"kind": "lucky_minor", "label": f"欧皇 · 中{won_count}次"}
    if lost_count >= 5 and win_rate_pct <= 40:
        return {"kind": "unlucky_minor", "label": f"非酋 · 黑{lost_count}次"}
    return None


def deterministic_uniform(server_seed: str, context_key: str) -> float:
    """Derive a verifiable deterministic uniform random float in `(0, 1)` from `server_seed`."""
    digest = hmac.new(
        server_seed.encode("utf-8"),
        context_key.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    val64 = struct.unpack(">Q", digest[:8])[0]
    return (float(val64) + 0.5) / float(1 << 64)


def run_weighted_bucket_draw(
    *,
    server_seed: str,
    pt_date: str,
    window_idx: int,
    bucket_id: str,
    pool_available: int,
    applicants: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Execute verifiable weighted without-replacement draw with full-grant guarantee.

    Each item in `applicants` must contain:
      `discord_id`: str, `requested_quota`: int, `weight`: float.

    Returns `(scored_results, remaining_unallocated_pool)` where each result has:
      `discord_id`, `requested_quota`, `weight`, `rand_u`, `score`, `won` (bool), `granted_quota` (int).
    """
    rem = max(0, int(pool_available))
    scored: list[dict[str, Any]] = []
    for app in applicants:
        did = str(app["discord_id"])
        q_req = max(1, int(app["requested_quota"]))
        w = max(1e-6, float(app["weight"]))
        r_u = deterministic_uniform(server_seed, f"{pt_date}:{window_idx}:{bucket_id}:{did}")
        # Efraimidis-Spirakis log-key: ln(r_u) / w (strictly monotonic with r_u ** (1/w), zero underflow)
        score = math.log(r_u) / w
        scored.append(
            {
                **app,
                "discord_id": did,
                "requested_quota": q_req,
                "weight": round(w, 6),
                "rand_u": round(r_u, 8),
                "score": score,
            }
        )

    scored.sort(key=lambda item: (item["score"], item["discord_id"]), reverse=True)

    for item in scored:
        q_req = item["requested_quota"]
        if rem >= q_req:
            item["won"] = True
            item["granted_quota"] = q_req
            rem -= q_req
        else:
            item["won"] = False
            item["granted_quota"] = 0
    return scored, rem


# ------------------------------------------------------------------ Stateless In-Memory Anti-Junk Detector


class InMemoryRepeatTracker:
    """Tracks recent `(subject, msg_hash)` timestamps in RAM only (zero chat text persisted)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], list[float]] = {}

    def record_and_check_burst(self, subject_id: str, msg_hash: str, *, now: float | None = None) -> bool:
        """Return True if the exact same message hash was fired >= 3 times within 45s in rapid succession."""
        if not subject_id or not msg_hash:
            return False
        ts = time.time() if now is None else float(now)
        key = (subject_id, msg_hash)
        with self._lock:
            if len(self._hits) > 4096:
                cutoff_gc = ts - 60.0
                stale = [k for k, arr in self._hits.items() if not arr or arr[-1] < cutoff_gc]
                for k in stale:
                    self._hits.pop(k, None)
            arr = [t for t in self._hits.get(key, []) if (ts - t) <= 45.0]
            arr.append(ts)
            self._hits[key] = arr
            if len(arr) >= 3:
                span = arr[-1] - arr[-3]
                if span <= 12.0:
                    return True
        return False

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


REPEAT_TRACKER = InMemoryRepeatTracker()


def _extract_text_parts_from_openai(data: dict[str, Any]) -> tuple[str, int, int | None]:
    messages = data.get("messages")
    if not isinstance(messages, list):
        return "", 0, None
    total_chars = 0
    last_user_text = ""
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").lower()
        content = msg.get("content")
        piece = ""
        if isinstance(content, str):
            piece = content
        elif isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            piece = "\n".join(parts)
        total_chars += len(piece.strip())
        if role == "user" and piece.strip():
            last_user_text = piece
    max_tok_raw = data.get("max_completion_tokens")
    if max_tok_raw is None:
        max_tok_raw = data.get("max_tokens")
    max_tok = int(max_tok_raw) if isinstance(max_tok_raw, int) and max_tok_raw > 0 else None
    return last_user_text, total_chars, max_tok


def _extract_text_parts_from_gemini(data: dict[str, Any]) -> tuple[str, int, int | None]:
    contents = data.get("contents")
    total_chars = 0
    last_user_text = ""
    sys_inst = data.get("systemInstruction") or data.get("system_instruction")
    if isinstance(sys_inst, dict):
        for p in sys_inst.get("parts") or []:
            if isinstance(p, dict) and isinstance(p.get("text"), str):
                total_chars += len(p["text"].strip())
    if isinstance(contents, list):
        for item in contents:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user").lower()
            parts_txt = [
                p["text"]
                for p in (item.get("parts") or [])
                if isinstance(p, dict) and isinstance(p.get("text"), str)
            ]
            piece = "\n".join(parts_txt)
            total_chars += len(piece.strip())
            if role in ("user", "") and piece.strip():
                last_user_text = piece
    gen_cfg = data.get("generationConfig") or data.get("generation_config") or {}
    max_tok_raw = gen_cfg.get("maxOutputTokens") if isinstance(gen_cfg, dict) else None
    max_tok = int(max_tok_raw) if isinstance(max_tok_raw, int) and max_tok_raw > 0 else None
    return last_user_text, total_chars, max_tok


def inspect_request_for_junk(
    body_bytes: bytes,
    *,
    protocol: str = "openai",
    subject_id: str = "",
    now: float | None = None,
) -> JunkCheckResult:
    """Inspect a generation request in RAM without storing any prompt content on disk."""
    if not body_bytes:
        return JunkCheckResult(is_junk_strike=False)
    try:
        data = json.loads(body_bytes.decode("utf-8", errors="ignore"))
    except Exception:
        return JunkCheckResult(is_junk_strike=False)
    if not isinstance(data, dict):
        return JunkCheckResult(is_junk_strike=False)

    if protocol == "gemini":
        last_user, total_chars, max_tok = _extract_text_parts_from_gemini(data)
    else:
        last_user, total_chars, max_tok = _extract_text_parts_from_openai(data)

    compact_user = "".join(last_user.split())
    msg_hash = (
        hashlib.sha256(compact_user.encode("utf-8")).hexdigest()[:16]
        if compact_user
        else "empty"
    )

    # 1. Artificially tiny max_tokens (e.g. max_tokens=1..8) used by quota-burning scripts
    if max_tok is not None and 0 < max_tok <= 8:
        return JunkCheckResult(
            is_junk_strike=True,
            reason="将最大输出 Token 限制在 <=8 刷消耗次数",
            msg_hash=msg_hash,
        )

    # 2. Extremely short empty/1-2 char payload without any roleplay context
    if total_chars < 6 or (len(compact_user) <= 2 and total_chars < 40):
        return JunkCheckResult(
            is_junk_strike=True,
            reason="发送极短无意义字符请求",
            msg_hash=msg_hash,
        )

    # 3. Single-character keyboard-mash / padding spam (e.g. "11111111", "aaaaaaaa")
    if len(compact_user) >= 4 and len(set(compact_user.lower())) <= 2 and total_chars < 120:
        return JunkCheckResult(
            is_junk_strike=True,
            reason="发送重复单字符填充文本刷次数",
            msg_hash=msg_hash,
        )

    # 4. High-frequency rapid burst of identical prompt hash
    if subject_id and REPEAT_TRACKER.record_and_check_burst(subject_id, msg_hash, now=now):
        return JunkCheckResult(
            is_junk_strike=True,
            reason="短时间内高频机械重复发送相同请求刷次数",
            msg_hash=msg_hash,
        )

    return JunkCheckResult(is_junk_strike=False, msg_hash=msg_hash)
