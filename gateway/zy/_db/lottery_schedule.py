"""Beijing rolling windows, pool configuration and schedule synchronization."""
from __future__ import annotations

from typing import Any

from ..lottery_engine import WindowSlot


def evenly_spaced_window_times(count: int | str) -> str:
    from . import lottery as _lottery

    if not _lottery.db.re.fullmatch(r"[1-8]", str(count).strip()):
        raise ValueError("每日锅数须为 1 至 8 的整数")
    count = int(count)
    return ",".join(f"{minute // 60:02d}:{minute % 60:02d}"
                    for minute in (i * 1440 // count for i in range(count)))


def build_bjt_rolling_schedule(bjt_date: str, window_times_raw: str, window_minutes: int) -> list[WindowSlot]:
    """Number windows by Beijing start date. The last may close after midnight."""
    from . import lottery as _lottery

    midnight = _lottery.datetime.combine(
        _lottery.date.fromisoformat(bjt_date), _lottery.datetime.min.time(), _lottery.BJT_TZ
    ).timestamp()
    times = sorted(_lottery.parse_window_times_bjt(window_times_raw))
    starts = [midnight + h * 3600 + m * 60 for h, m in times]
    starts.append(starts[0] + 86400)
    duration = max(1, min(360, window_minutes)) * 60
    return [
        _lottery.db.WindowSlot(
            bjt_date, i + 1, f"{h:02d}:{m:02d}", starts[i], min(starts[i] + duration, starts[i + 1])
        )
        for i, (h, m) in enumerate(times)
    ]


class LotteryScheduleMixin:
    def is_lottery_mode_enabled(self) -> bool:
        return True

    def get_lottery_config(self) -> dict[str, Any]:
        from . import lottery as _lottery

        with self._lock, _lottery.db.closing(self._connect()) as conn:
            conn.execute("BEGIN")
            settings = dict(conn.execute("SELECT key,value FROM system_settings"))
            limits = _lottery.db.thresholds(settings, self.pool_min_benchmarks(conn))

        def _f(key: str, default: float, lo: float, hi: float) -> float:
            try:
                value = float(settings.get(key) or default)
                return max(lo, min(hi, value)) if _lottery.db.math.isfinite(value) else default
            except ValueError:
                return default

        def _i(key: str, default: int, lo: int, hi: int) -> int:
            try:
                return max(lo, min(hi, int(float(settings.get(key) or default))))
            except (ValueError, OverflowError):
                return default

        times = settings.get("lottery_window_times_bjt") or _lottery.db.DEFAULT_WINDOW_TIMES_BJT
        return {
            **limits,
            "enabled": self.is_lottery_mode_enabled(),
            "window_times_bjt": times,
            "daily_window_count": len(_lottery.parse_window_times_bjt(times)),
            "window_minutes": _i("lottery_window_minutes", _lottery.db.DEFAULT_WINDOW_MINUTES, 1, 360),
            "pool_safety_ratio": _f("lottery_pool_safety_ratio", _lottery.db.DEFAULT_POOL_SAFETY_RATIO, 0.1, 1.0),
            "weight_alpha": _lottery.db.DEFAULT_WEIGHT_ALPHA,
            "pity_multiplier": _lottery.db.DEFAULT_PITY_MULTIPLIER,
            "penalty_factor": _lottery.db.DEFAULT_PENALTY_FACTOR,
            "freeze_stacks": _lottery.db.FREEZE_PENALTY_STACKS,
            "waste_threshold_pct": 70,
        }

    def resolve_bucket_daily_pool(
        self, bucket: dict[str, Any], *, caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None,
    ) -> int:
        return self._raw_bucket_daily_pool(bucket, caps_map=caps_map, safety_ratio=safety_ratio)

    def _raw_bucket_daily_pool(
        self,
        bucket: dict[str, Any],
        *,
        caps_map: dict[str, int] | None = None,
        safety_ratio: float | None = None,
    ) -> int:
        ov = int(bucket.get("daily_pool_override", -1))
        caps = self._load_cached_upstream_caps() if caps_map is None else caps_map
        ratio = (
            self.get_lottery_config()["pool_safety_ratio"]
            if safety_ratio is None
            else max(0.1, min(1.0, float(safety_ratio)))
        )
        bid = str(bucket["id"])
        raw_cap = max(0, int(caps.get(bid, 0))) if caps else 0
        return int((min(raw_cap, ov) if ov >= 0 else raw_cap) * ratio)

    @staticmethod
    def _next_regular_end_locked(conn, after):
        row = conn.execute("""SELECT end_ts FROM lottery_windows
            WHERE is_bonus=0 AND end_ts>? ORDER BY end_ts LIMIT 1""", (after,)).fetchone()
        if not row:
            raise ValueError("缺少下一常规锅排班")
        return float(row[0])

    @staticmethod
    def _open_window_locked(conn, ts):
        return conn.execute("""SELECT * FROM lottery_windows
            WHERE status='pending' AND start_ts<=? AND end_ts>?
            ORDER BY start_ts DESC, window_idx LIMIT 1""", (ts, ts)).fetchone()

    @staticmethod
    def _shorten_cycle_locked(conn, deadline, ts):
        conn.execute("""UPDATE quota_grants SET expires_at=?, shortened_exempt=1, updated_at=?
            WHERE status='active' AND window_idx>=1 AND expires_at>?""", (deadline, ts, deadline))

    def _ensure_day_windows_locked(self, conn, cfg, ts):
        from . import lottery as _lottery

        today = _lottery.db.bjt_now(ts).date()
        previous = conn.execute("""SELECT MIN(end_ts) FROM lottery_windows
            WHERE is_bonus=0 AND end_ts>?""", (ts,)).fetchone()[0]
        for offset in (-1, 0, 1):
            day = (today + _lottery.timedelta(days=offset)).isoformat()
            slots = _lottery.build_bjt_rolling_schedule(day, cfg["window_times_bjt"], cfg["window_minutes"])
            self._sync_schedule_locked(conn, day, slots, ts)
        if previous is not None:
            deadline = self._next_regular_end_locked(conn, ts)
            if deadline < previous:
                self._shorten_cycle_locked(conn, deadline, ts)

    @staticmethod
    def _sync_schedule_locked(conn, pt_day, scheduled_slots, ts):
        from . import lottery as _lottery

        existing_rows = {
            int(r["window_idx"]): r
            for r in conn.execute(
                "SELECT * FROM lottery_windows WHERE pt_date = ? ORDER BY window_idx ASC",
                (pt_day,),
            ).fetchall()
        }
        scheduled_indices = {s.window_idx for s in scheduled_slots}
        for slot in scheduled_slots:
            ex = existing_rows.get(slot.window_idx)
            if ex is None:
                seed = _lottery.db.secrets.token_hex(32)
                shash = _lottery.db.hashlib.sha256(seed.encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT INTO lottery_windows
                    (pt_date, window_idx, label_bjt, start_ts, end_ts, is_bonus, status, server_seed, seed_hash, summary_json, settled_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 0, 'pending', ?, ?, '{}', 0, ?)
                    """,
                    (pt_day, slot.window_idx, slot.label_bjt, slot.start_ts, slot.end_ts, seed, shash, ts),
                )
            elif ex["is_bonus"] or ex["manual_override"]:
                continue
            elif ex["status"] == "settled" and ex["end_ts"] <= ts:
                # A schedule edit can move an empty automatic draw back into the future.
                if (ex["label_bjt"], ex["start_ts"], ex["end_ts"]) == (slot.label_bjt, slot.start_ts, slot.end_ts):
                    continue
                conn.execute(
                    """
                    UPDATE lottery_windows AS w SET label_bjt=?, start_ts=?, end_ts=?,
                        status=CASE WHEN ? THEN 'pending' ELSE status END,
                        settled_at=CASE WHEN ? THEN 0 ELSE settled_at END,
                        summary_json=CASE WHEN ? THEN '{}' ELSE summary_json END
                    WHERE pt_date=? AND window_idx=? AND status='settled' AND manual_override=0
                      AND NOT EXISTS (SELECT 1 FROM lottery_applications a
                                      WHERE a.pt_date=w.pt_date AND a.window_idx=w.window_idx)
                      AND NOT EXISTS (SELECT 1 FROM quota_grants g
                                      WHERE g.pt_date=w.pt_date AND g.window_idx=w.window_idx)
                    """,
                    (slot.label_bjt, slot.start_ts, slot.end_ts, *([slot.end_ts > ts] * 3), pt_day, slot.window_idx),
                )
            elif ex["status"] == "pending" and (
                ex["label_bjt"], ex["start_ts"], ex["end_ts"]
            ) != (slot.label_bjt, slot.start_ts, slot.end_ts):
                conn.execute(
                    """
                    UPDATE lottery_windows
                    SET label_bjt=?, start_ts=?, end_ts=?, created_at=?
                    WHERE pt_date=? AND window_idx=? AND status='pending' AND manual_override=0
                    """,
                    (slot.label_bjt, slot.start_ts, slot.end_ts, ts, pt_day, slot.window_idx),
                )
        # Remove obsolete unsettled non-bonus slots if admin reduced window count
        for w_idx, ex in existing_rows.items():
            if (w_idx not in scheduled_indices and not ex["is_bonus"] and not ex["manual_override"]
                    and ex["status"] == "pending"):
                conn.execute("""UPDATE lottery_applications SET status='cancelled', note='管理员调整排班', updated_at=?
                    WHERE pt_date=? AND window_idx=? AND status='pending'""", (ts, pt_day, w_idx))
                conn.execute(
                    "DELETE FROM lottery_windows WHERE pt_date=? AND window_idx=? AND status='pending' AND manual_override=0",
                    (pt_day, w_idx),
                )
