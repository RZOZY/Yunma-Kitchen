#!/usr/bin/env bash
# Yunmao-Kitchen 原生 Linux 一键部署脚本（免 Docker 即可在 Ubuntu/Debian VPS 24h 托管）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

DATA_DIR="${EGG_DATA_DIR:-$ROOT_DIR/data}"
if [[ "$DATA_DIR" != /* ]]; then
  DATA_DIR="$ROOT_DIR/${DATA_DIR#./}"
fi
export EGG_DATA_DIR="$DATA_DIR"

tunnel_disabled() {
  local mode="${YUNMAO_ENV_MODE:-prod}"
  local flag="${DISABLE_CLOUDFLARED_TUNNEL:-0}"
  mode="${mode,,}"
  flag="${flag,,}"
  [[ "$mode" == "staging" || "$flag" == "1" || "$flag" == "true" || "$flag" == "yes" || "$flag" == "on" ]]
}

private_dirs=("$DATA_DIR"/{gateway,aistudio,mihomo,logs,pids,backups} "$ROOT_DIR/gateway/cache")
mkdir -p "$ROOT_DIR/bin"
mkdir -p -m 700 "${private_dirs[@]}"
chmod 700 "${private_dirs[@]}"

echo "=== [1/5] 检查基础依赖 (Python 3 / curl / gzip) ==="
if ! command -v python3 >/dev/null 2>&1; then
  echo "正在安装 python3 与 venv..."
  apt-get update -y && apt-get install -y python3 python3-venv python3-pip curl gzip tar
fi

if [ ! -d "$ROOT_DIR/.venv" ]; then
  python3 -m venv "$ROOT_DIR/.venv"
fi
"$ROOT_DIR/.venv/bin/pip" install --upgrade pip >/dev/null
"$ROOT_DIR/.venv/bin/pip" install -r "$ROOT_DIR/requirements.txt"

echo "=== [2/5] 下载单文件 Mihomo (仅监听 127.0.0.1) 与 cloudflared ==="
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) MI_ARCH="amd64"; CF_ARCH="amd64" ;;
  aarch64|arm64) MI_ARCH="arm64"; CF_ARCH="arm64" ;;
  *) echo "暂不支持的架构: $ARCH"; exit 1 ;;
esac

if [ ! -x "$ROOT_DIR/bin/mihomo" ]; then
  echo "正在下载 mihomo (linux-$MI_ARCH)..."
  MI_URL="$(curl -fsSL https://api.github.com/repos/MetaCubeX/mihomo/releases/latest \
    | grep -Eo "https://[^\"]+mihomo-linux-${MI_ARCH}-v[0-9.]+\.gz" | head -n 1 || true)"
  if [ -n "$MI_URL" ]; then
    curl -fsSL "$MI_URL" | gunzip > "$ROOT_DIR/bin/mihomo"
    chmod +x "$ROOT_DIR/bin/mihomo"
  else
    echo "自动获取 Mihomo 最新版本链接失败，请手动下载 mihomo 放入 $ROOT_DIR/bin/mihomo"
  fi
fi

if tunnel_disabled; then
  echo "检测到隔离/禁隧道模式 (YUNMAO_ENV_MODE=${YUNMAO_ENV_MODE:-prod}, DISABLE_CLOUDFLARED_TUNNEL=${DISABLE_CLOUDFLARED_TUNNEL:-0})，跳过 cloudflared 下载"
elif [ ! -x "$ROOT_DIR/bin/cloudflared" ]; then
  echo "正在下载 cloudflared (linux-$CF_ARCH)..."
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CF_ARCH}" \
    -o "$ROOT_DIR/bin/cloudflared"
  chmod +x "$ROOT_DIR/bin/cloudflared"
fi

echo "=== [3/5] 初始化 .env 与默认安全 Mihomo 本机配置 ==="
if [ ! -f "$ROOT_DIR/.env" ]; then
  umask 077
  # 在同一进程中生成并写入凭据，避免密钥出现在命令行参数中；默认保持 SITE_MAINTENANCE_CLOSED=1（Fail-Closed）。
  python3 - <<'PYTHON'
import os, secrets
from pathlib import Path

env_mode = (os.getenv("YUNMAO_ENV_MODE") or "prod").strip().lower() or "prod"
disable_cf = "1" if env_mode == "staging" or (os.getenv("DISABLE_CLOUDFLARED_TUNNEL") or "0").strip().lower() in ("1", "true", "yes", "on") else "0"
credentials = {
    "GATEWAY_ADMIN_PASSWORD": secrets.token_urlsafe(12),
    "AISTUDIO_WEB_PASSWORD": secrets.token_urlsafe(24),
    "GATEWAY_UPSTREAM_API_KEY": secrets.token_hex(32),
    "EGG_INTERNAL_RELAY_SECRET": secrets.token_urlsafe(32),
    "GATEWAY_ADMIN_PORTAL_TOKEN": secrets.token_hex(12),
    "GATEWAY_ADMIN_SECRET": secrets.token_urlsafe(32),
    "GATEWAY_PORTAL_SECRET": secrets.token_urlsafe(32),
    "YUNMAO_ENV_MODE": env_mode,
    "DISABLE_CLOUDFLARED_TUNNEL": disable_cf,
    "SITE_MAINTENANCE_CLOSED": os.getenv("SITE_MAINTENANCE_CLOSED", "1"),
    "GATEWAY_NODE_ID": os.getenv("GATEWAY_NODE_ID") or ("yunmao-staging-az" if env_mode == "staging" else "yunmao-aws-jp"),
}
template = Path(".env.example").read_text(encoding="utf-8")
with Path(".env").open("x", encoding="utf-8") as env:
    for line in template.splitlines(keepends=True):
        key = line.partition("=")[0]
        env.write(f"{key}={credentials[key]}\n" if key in credentials else line)
PYTHON
  chmod 600 "$ROOT_DIR/.env"
  echo "已自动生成 .env（管理密码与私密入口令牌已写入 .env，权限 0600，默认闭站维护态）"
fi

if [ ! -f "$DATA_DIR/aistudio/config.yaml" ] && [ -f "$ROOT_DIR/aistudio-api/config.yaml" ]; then
  cp "$ROOT_DIR/aistudio-api/config.yaml" "$DATA_DIR/aistudio/config.yaml"
fi

# 全程保留既有 site_maintenance_closed 数据库值（绝不重置为 0）。
"$ROOT_DIR/.venv/bin/python" -c "
import os, sqlite3, sys
from pathlib import Path
sys.path.insert(0, '$ROOT_DIR')
db_path = Path(os.environ['EGG_DATA_DIR']) / 'gateway' / 'egg_relay.db'
prev_closed = None
if db_path.is_file():
    with sqlite3.connect(str(db_path)) as conn:
        if conn.execute(\"SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'\").fetchone():
            row = conn.execute(\"SELECT value FROM system_settings WHERE key='site_maintenance_closed'\").fetchone()
            if row is not None:
                prev_closed = row[0]
from gateway.zy import mihomo_mgr, db
mihomo_mgr.write_default_direct_config_if_missing()
store = db.get_store()
if prev_closed is not None:
    store.set_setting('site_maintenance_closed', str(prev_closed))
print('已初始化 SQLite 数据库与 127.0.0.1-only Mihomo 默认配置（保留既有闭站态）')
"

echo "=== [4/5] 准备 aistudio-api 上游依赖与 waa-signer ==="
if [ -f "$ROOT_DIR/aistudio-api/install.sh" ]; then
  (cd "$ROOT_DIR/aistudio-api" && bash install.sh || echo "提示：aistudio-api install.sh 返回警告，启动前请核对上游环境与日志")
fi

echo "=== [5/5] 安装完成！核对 .env 后执行以下命令拉起 24h 全栈服务 ==="
echo "  bash $ROOT_DIR/scripts/linux/run_stack.sh start"
echo "  bash $ROOT_DIR/scripts/linux/run_stack.sh status"
