#!/usr/bin/env bash
# 一键迁机备份/恢复脚本（全程保留既有 site_maintenance_closed 数据库值，绝不自动开站）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="$ROOT_DIR/.venv/bin/python"
[ -x "$PY" ] || PY="python3"

DATA_DIR="${EGG_DATA_DIR:-$ROOT_DIR/data}"
if [[ "$DATA_DIR" != /* ]]; then
  DATA_DIR="$ROOT_DIR/${DATA_DIR#./}"
fi
export EGG_DATA_DIR="$DATA_DIR"

cmd="${1:-}"
case "$cmd" in
  export)
    OUT="${2:-$ROOT_DIR/yunmao-kitchen-migration-$(date +%Y%m%d-%H%M%S).tar.gz}"
    "$PY" - "$ROOT_DIR" "$OUT" <<'PYTHON'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from gateway.zy import db, backup_mgr

raw = backup_mgr.export_migration_tar_bytes(db.get_store())
out_path = Path(sys.argv[2])
out_path.write_bytes(raw)
print("✅ 迁移包已导出:", str(out_path), f"({len(raw)} bytes)")
PYTHON
    ;;
  import)
    SRC="${2:-}"
    if [ -z "$SRC" ] || [ ! -f "$SRC" ]; then
      echo "用法: $0 import <migration.tar.gz>"
      exit 1
    fi
    "$PY" - "$ROOT_DIR" "$SRC" <<'PYTHON'
import os, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from gateway.zy import backup_mgr

db_path = Path(os.environ["EGG_DATA_DIR"]) / "gateway" / "egg_relay.db"
prev_closed = None
if db_path.is_file():
    with sqlite3.connect(str(db_path)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'").fetchone():
            row = conn.execute("SELECT value FROM system_settings WHERE key='site_maintenance_closed'").fetchone()
            if row is not None:
                prev_closed = str(row[0])

res = backup_mgr.import_migration_tar_bytes(Path(sys.argv[2]).read_bytes())

if db_path.is_file():
    with sqlite3.connect(str(db_path)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'").fetchone():
            row = conn.execute("SELECT value FROM system_settings WHERE key='site_maintenance_closed'").fetchone()
            imported_val = str(row[0]) if row is not None else None
            # 保留既有闭站态（原为 '1' 时绝不被重置为 '0'；缺失时遵循 Fail-Closed）
            final_val = "1" if prev_closed == "1" else (imported_val if imported_val is not None else (prev_closed if prev_closed is not None else "1"))
            conn.execute(
                "INSERT OR REPLACE INTO system_settings(key, value) VALUES ('site_maintenance_closed', ?)",
                (final_val,),
            )
            conn.commit()
print("✅ 迁移包恢复完成（已保留闭站维护状态）:", res)
PYTHON
    ;;
  *)
    echo "用法:"
    echo "  $0 export [输出路径.tar.gz]"
    echo "  $0 import <迁移包.tar.gz>"
    exit 1
    ;;
esac
