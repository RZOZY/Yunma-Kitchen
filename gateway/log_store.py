"""SQLite WAL access logs with seven-cycle retention."""

from __future__ import annotations

import json
import os
import threading
import time
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

LOG_FILE = Path(
    os.getenv("GATEWAY_LOG_FILE", str(Path(__file__).resolve().parent / "cache" / "logs.json"))
)
MAX_ITEMS = 20000
_LOCK = threading.Lock()
_DEFAULT_LOG = LOG_FILE

# ------------------------------------------------------------------ 周期与留存


def retention_cutoff_ts(
    now: float | None = None, *, cutoff_hour: int = 16, keep_cycles: int = 7
) -> float:
    """返回最早该保留的时间戳（本地时区）。

    16:00 换日：当前时间 < 16:00 时，本周期从昨天 16:00 开始，否则从今天 16:00。
    保留 keep_cycles 个周期（含当前），所以最早起点是
    `current_cycle_start - (keep_cycles - 1) 天`。
    """
    current = time.time() if now is None else float(now)
    local = datetime.fromtimestamp(current)
    start = local.replace(hour=cutoff_hour, minute=0, second=0, microsecond=0)
    if local.hour < cutoff_hour:
        start -= timedelta(days=1)
    keep = max(1, int(keep_cycles))
    return (start - timedelta(days=keep - 1)).timestamp()


@contextmanager
def _database():
    root = Path(os.getenv("EGG_DATA_DIR") or Path(__file__).resolve().parents[1] / "data")
    path = (LOG_FILE.with_suffix(".db") if LOG_FILE != _DEFAULT_LOG or os.getenv("GATEWAY_LOG_FILE")
            else root / "gateway" / "logs.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, closing(sqlite3.connect(path, timeout=5)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""CREATE TABLE IF NOT EXISTS access_logs(
            id INTEGER PRIMARY KEY, ts REAL NOT NULL, key_id TEXT, model TEXT, status INTEGER, payload TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS access_ts ON access_logs(ts)")
        if not conn.execute("PRAGMA user_version").fetchone()[0]:
            if LOG_FILE.is_file():
                try:
                    old = json.loads(LOG_FILE.read_text("utf8")).get("logs", [])
                    for row in reversed(old[:MAX_ITEMS]):
                        if isinstance(row, dict) and "key_id" in row and "ts" in row:
                            _insert(conn, row)
                except (ValueError, OSError, AttributeError, TypeError):
                    pass
            conn.execute("PRAGMA user_version=1")
        yield conn


def _insert(conn, row):
    conn.execute("INSERT INTO access_logs(ts,key_id,model,status,payload) VALUES(?,?,?,?,?)",
                 (row["ts"], row["key_id"], row.get("model", ""), row.get("status", 0),
                  json.dumps(row, ensure_ascii=False)))


def append(row):
    with _database() as conn:
        _insert(conn, row)
        conn.execute("DELETE FROM access_logs WHERE ts<?", (retention_cutoff_ts(),))
        conn.execute("DELETE FROM access_logs WHERE id <= (SELECT MAX(id)-? FROM access_logs)", (MAX_ITEMS,))


def save(*, force=False):
    # Each append commits before returning.
    pass


def load():
    with _database() as conn:
        return conn.execute("SELECT COUNT(*) FROM access_logs WHERE ts>=?", (retention_cutoff_ts(),)).fetchone()[0]


def reset_for_test():
    # No resident state.
    pass


# ------------------------------------------------------------------ 写入


def _as_int(value: Any) -> int | None:
    """usage 里的数值转 int；缺失/非数字一律当 None，不写 0 冒充。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def record(
    *,
    key_id: str,
    key_name: str,
    model: str,
    status: int,
    duration_ms: float,
    is_cache: bool = False,
    is_stream: bool = False,
    error_type: str | None = None,
    error_message: str | None = None,
    quota_used: int | None = None,
    quota_limit: int | None = None,
    usage: dict[str, Any] | None = None,
) -> None:
    u = usage if isinstance(usage, dict) else {}
    append(
        {
            "ts": time.time(),
            "key_id": key_id,
            "key_name": key_name or "",
            "model": model or "",
            "status": int(status),
            "duration_ms": round(float(duration_ms), 1),
            "is_cache": bool(is_cache),
            "is_stream": bool(is_stream),
            "error_type": error_type or "",
            "error_message": (error_message or "")[:300],
            "quota_used": quota_used,
            "quota_limit": quota_limit,
            "prompt_tokens": _as_int(u.get("prompt_tokens")),
            "completion_tokens": _as_int(u.get("completion_tokens")),
            "total_tokens": _as_int(u.get("total_tokens")),
        }
    )


# ------------------------------------------------------------------ 查询


def _select(fields, key_id, model, only_error, start_ts, end_ts, tail=""):
    clauses = ["ts>=?"]
    params = [max(retention_cutoff_ts(), start_ts or 0)]
    for clause, value in (("key_id=?", key_id or None), ("model=?", model or None), ("ts<?", end_ts)):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    if only_error:
        clauses.append("status>=400")
    with _database() as conn:
        return conn.execute(f"SELECT {fields} FROM access_logs WHERE {' AND '.join(clauses)} {tail}", params).fetchall()


def query(
    key_id: str | None = None,
    model: str | None = None,
    only_error: bool = False,
    limit: int = 200,
    start_ts: float | None = None,
    end_ts: float | None = None,
) -> list[dict[str, Any]]:
    rows = _select("payload", key_id, model, only_error, start_ts, end_ts,
                   f"ORDER BY ts DESC,id DESC LIMIT {max(0, int(limit))}")
    return [json.loads(row[0]) for row in rows]


def stats(
    key_id: str | None = None,
    model: str | None = None,
    only_error: bool = False,
    start_ts: float | None = None,
    end_ts: float | None = None,
) -> dict[str, Any]:
    """所有筛选条件一起生效，统计口径与列表完全一致。"""
    fields = ["count(*)", "sum(status=200)", "sum(status!=200)"]
    fields.extend(f"sum(json_extract(payload,'$.{key}'))" for key in
                  ("is_cache", "prompt_tokens", "completion_tokens", "total_tokens"))
    row, = _select(",".join(fields), key_id, model, only_error, start_ts, end_ts)
    return dict(zip(("total", "ok", "error", "cache_hits", "prompt_tokens", "completion_tokens", "total_tokens"),
                    (v or 0 for v in row)))


def models_of(
    key_id: str | None = None,
    start_ts: float | None = None,
    end_ts: float | None = None,
) -> list[str]:
    return sorted(r[0] for r in _select("DISTINCT model", key_id, None, False, start_ts, end_ts) if r[0])


def clear() -> int:
    with _database() as conn:
        return conn.execute("DELETE FROM access_logs").rowcount
