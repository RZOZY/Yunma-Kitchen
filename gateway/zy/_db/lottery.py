"""Lottery operations share the store lock and the caller's database connection."""
from __future__ import annotations

import logging
import sqlite3 as sqlite3
from datetime import date as date, datetime as datetime, timedelta as timedelta
from typing import Any

from ..identity import _AVATAR as _AVATAR, identity as identity
from ..lottery_engine import BJT_TZ as BJT_TZ, parse_window_times_bjt as parse_window_times_bjt
from ..time_utils import bjt_date_key
from .lottery_ops import LotteryOpsMixin as _LotteryOpsMixin
from .lottery_schedule import (
    LotteryScheduleMixin as _LotteryScheduleMixin,
    build_bjt_rolling_schedule as build_bjt_rolling_schedule,
    evenly_spaced_window_times as evenly_spaced_window_times,
)
from .lottery_settlement import LotterySettlementMixin as _LotterySettlementMixin
from .lottery_views import LotteryViewsMixin as _LotteryViewsMixin


class LotteryMixin(_LotteryScheduleMixin, _LotterySettlementMixin, _LotteryOpsMixin, _LotteryViewsMixin):
    _ACTIVE_GRANT = """status='active' AND granted_quota > returned_quota + reclaimed_quota + orphaned_locked_quota + used_valid
        AND ((expires_at <= 0 AND pt_date=?) OR (expires_at > 0 AND expires_at > ?))"""

    async def refresh_draw_snapshot(self):
        """A failed refresh must still allow the draw to enter waiting or time out."""
        try:
            await self.refresh_upstream_matrix(sync_caps=True)
        except Exception:
            logging.getLogger(__name__).exception("Pre-draw sample failed")

    def tick_lottery_and_audits(self, *, now: float | None = None, peer_ready: bool = False) -> dict[str, Any]:
        """Reclaim, audit, size and draw in a single authoritative transaction."""
        ts = db.time.time() if now is None else float(now)
        self._maybe_prune_logs(ts)
        pt_today = db.pt_date_key(ts)
        settled_windows: list[tuple[str, int]] = []
        audited = 0

        with self._lock:
            conn = self._connect()
            try:
                cfg = self.get_lottery_config()
                buckets = [b for b in self.list_buckets() if b.get("enabled", True)]
                conn.execute("BEGIN IMMEDIATE")
                self._decay_locked(conn, ts)
                swept = self._sweep_members_locked(conn, ts)
                self._ensure_day_windows_locked(conn, cfg, ts)
                due_rows = conn.execute(
                    """SELECT * FROM lottery_windows
                       WHERE status IN ('pending','awaiting_snapshot') AND end_ts<=?
                       ORDER BY end_ts, is_bonus, window_idx""",
                    (ts,),
                ).fetchall()
                primary = self.peer.is_draw_primary() and not self.peer.is_fenced
                expired_comp = primary and conn.execute("""UPDATE quota_grants
                    SET status='expired', audit_status='exempt_manual', updated_at=?
                    WHERE window_idx<0 AND status='active' AND expires_at>0 AND expires_at<=?""",
                    (ts, ts)).rowcount
                if primary:
                    audited = self._reclaim_and_audit_due_grants_locked(conn, ts)
                    for row in due_rows:
                        status = self._settle_single_window_locked(conn, row, cfg=cfg, buckets=buckets, ts=ts)
                        if status == "settled":
                            settled_windows.append((row["pt_date"], row["window_idx"]))
                conn.commit()
            finally:
                conn.close()
        if swept or settled_windows or audited or expired_comp:
            self.peer.schedule_notify()
        return {"pt_date": pt_today, "bjt_date": bjt_date_key(ts),
                "audited_grants": audited, "settled_windows": settled_windows}

# db builds ZyStore with LotteryMixin, so expose the class before importing db.
from .. import db  # noqa: E402
from .standing import PreBlacklistError as PreBlacklistError  # noqa: E402
