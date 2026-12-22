#!/usr/bin/env bash
# 一键迁机备份/恢复脚本（Altare -> GitHub 教育包 DigitalOcean / Azure 无痛迁移）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY="$ROOT_DIR/.venv/bin/python"
[ -x "$PY" ] || PY="python3"

cmd="${1:-}"
case "$cmd" in
  export)
    OUT="${2:-$ROOT_DIR/yunma-kitchen-migration-$(date +%Y%m%d-%H%M%S).tar.gz}"
    "$PY" -c "
import sys; sys.path.insert(0, '$ROOT_DIR')
from pathlib import Path
from gateway.zy import db, backup_mgr
raw = backup_mgr.export_migration_tar_bytes(db.get_store())
Path('$OUT').write_bytes(raw)
print('✅ 迁移包已导出:', '$OUT', f'({len(raw)} bytes)')
"
    ;;
  import)
    SRC="${2:-}"
    if [ -z "$SRC" ] || [ ! -f "$SRC" ]; then
      echo "用法: $0 import <migration.tar.gz>"
      exit 1
    fi
    "$PY" -c "
import sys; sys.path.insert(0, '$ROOT_DIR')
from pathlib import Path
from gateway.zy import backup_mgr
res = backup_mgr.import_migration_tar_bytes(Path('$SRC').read_bytes())
print('✅ 迁移包恢复完成:', res)
"
    ;;
  *)
    echo "用法:"
    echo "  $0 export [输出路径.tar.gz]"
    echo "  $0 import <迁移包.tar.gz>"
    exit 1
    ;;
esac
