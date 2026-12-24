#!/usr/bin/env bash
# Yunma-Kitchen 原生 Linux 一键部署脚本（免 Docker 即可在任意 Ubuntu/Debian VPS 或受限容器环境中 24h 托管）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

mkdir -p "$ROOT_DIR/bin" "$ROOT_DIR/data/gateway" "$ROOT_DIR/data/aistudio" "$ROOT_DIR/data/mihomo" "$ROOT_DIR/data/logs"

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

if [ ! -x "$ROOT_DIR/bin/cloudflared" ]; then
  echo "正在下载 cloudflared (linux-$CF_ARCH)..."
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${CF_ARCH}" \
    -o "$ROOT_DIR/bin/cloudflared"
  chmod +x "$ROOT_DIR/bin/cloudflared"
fi

echo "=== [3/5] 初始化 .env 与默认安全 Mihomo 本机配置 ==="
if [ ! -f "$ROOT_DIR/.env" ]; then
  umask 077
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
  chmod 600 "$ROOT_DIR/.env"
  RAND_ADMIN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
  RAND_UP_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(14))')"
  RAND_PORTAL="$(python3 -c 'import secrets; print(secrets.token_hex(12))')"
  sed -i "s|^GATEWAY_ADMIN_PASSWORD=.*|GATEWAY_ADMIN_PASSWORD=${RAND_ADMIN}|" "$ROOT_DIR/.env"
  sed -i "s|^AISTUDIO_WEB_PASSWORD=.*|AISTUDIO_WEB_PASSWORD=${RAND_UP_PW}|" "$ROOT_DIR/.env"
  sed -i "s|^GATEWAY_UPSTREAM_API_KEY=.*|GATEWAY_UPSTREAM_API_KEY=${RAND_UP_PW}|" "$ROOT_DIR/.env"
  sed -i "s|^GATEWAY_ADMIN_PORTAL_TOKEN=.*|GATEWAY_ADMIN_PORTAL_TOKEN=${RAND_PORTAL}|" "$ROOT_DIR/.env"
  echo "已自动生成 .env（管理密码与私密入口令牌已写入 .env，权限 0600）"
fi

if [ ! -f "$ROOT_DIR/data/aistudio/config.yaml" ] && [ -f "$ROOT_DIR/aistudio-api/config.yaml" ]; then
  cp "$ROOT_DIR/aistudio-api/config.yaml" "$ROOT_DIR/data/aistudio/config.yaml"
fi

"$ROOT_DIR/.venv/bin/python" -c "
import sys; sys.path.insert(0, '$ROOT_DIR')
from gateway.zy import mihomo_mgr, db
mihomo_mgr.write_default_direct_config_if_missing()
db.get_store()
print('已初始化 SQLite 数据库与 127.0.0.1-only Mihomo 默认配置')
"

echo "=== [4/5] 准备 aistudio-api 上游依赖与 waa-signer ==="
if [ -f "$ROOT_DIR/aistudio-api/install.sh" ]; then
  (cd "$ROOT_DIR/aistudio-api" && bash install.sh || echo "提示：aistudio-api install.sh 返回警告，启动前请核对上游环境与日志")
fi

echo "=== [5/5] 安装完成！核对 .env 后执行以下命令拉起 24h 全栈服务 ==="
echo "  bash $ROOT_DIR/scripts/linux/run_stack.sh start"
echo "  bash $ROOT_DIR/scripts/linux/run_stack.sh status"
