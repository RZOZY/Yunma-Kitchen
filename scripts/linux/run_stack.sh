#!/usr/bin/env bash
# Native launcher and systemd entry point (single-primary Yunmao Kitchen).
set -euo pipefail
umask 077
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCRIPT="$ROOT_DIR/scripts/linux/run_stack.sh"
cd "$ROOT_DIR"

SYSTEMD_PREFIX=yunmao
SYSTEMD_TARGET=yunmao-kitchen.target
detect_systemd_target() {
  if [[ -f /etc/systemd/system/yunmao-kitchen.target ]]; then
    SYSTEMD_PREFIX=yunmao
    SYSTEMD_TARGET=yunmao-kitchen.target
    return 0
  fi
  if [[ -f /etc/systemd/system/yunma-kitchen.target ]]; then
    SYSTEMD_PREFIX=yunma
    SYSTEMD_TARGET=yunma-kitchen.target
    return 0
  fi
  return 1
}

systemd_managed() {
  [[ -d /run/systemd/system ]] && detect_systemd_target &&
    systemctl is-enabled "$SYSTEMD_TARGET" >/dev/null 2>&1
}

control() {
  if (( EUID )); then sudo -n /usr/bin/systemctl "$@"; else systemctl "$@"; fi
}

cmd=${1:-status}
if [[ ${YUNMA_SYSTEMD_INTERNAL:-0} != 1 ]] && systemd_managed; then
  case "$cmd" in
    start|restart) control "$cmd" "$SYSTEMD_TARGET"; cmd=systemd-wait ;;
    stop) control stop "$SYSTEMD_TARGET"; exit ;;
    reload-app) control restart "${SYSTEMD_PREFIX}-aistudio.service" "${SYSTEMD_PREFIX}-gateway.service"; exit ;;
    status) cmd=systemd-status ;;
  esac
  set -- "$cmd" "${@:2}"
fi

DATA_OWNER="$(stat -c '%U' "$ROOT_DIR/data" 2>/dev/null || true)"
if [[ $(id -u) == 0 && -n "$DATA_OWNER" && "$DATA_OWNER" != root ]] && id "$DATA_OWNER" &>/dev/null; then
  if [[ -f .env && ! -L .env && $(stat -c %u .env) == 0 ]]; then
    chmod 600 .env
    chown "$DATA_OWNER" .env
  fi
  exec runuser -u "$DATA_OWNER" -- bash "$SCRIPT" "$@"
fi
# An injected secret or staging guard takes precedence over .env.
injected_relay="${EGG_INTERNAL_RELAY_SECRET:-}"
injected_token="${CLOUDFLARE_TUNNEL_TOKEN:-}"
injected_env_mode="${YUNMAO_ENV_MODE:-}"
injected_disable_cf="${DISABLE_CLOUDFLARED_TUNNEL:-}"
injected_data_dir="${EGG_DATA_DIR:-}"
if [[ -f "$ROOT_DIR/.env" ]]; then
  chmod 600 "$ROOT_DIR/.env"
  set -a
  source "$ROOT_DIR/.env"
  set +a
fi
if [[ -n ${injected_token//[[:space:]]/} ]]; then
  CLOUDFLARE_TUNNEL_TOKEN=$injected_token
fi
if [[ -n ${injected_relay//[[:space:]]/} ]]; then
  EGG_INTERNAL_RELAY_SECRET=$injected_relay
fi
if [[ -n ${injected_env_mode//[[:space:]]/} ]]; then
  YUNMAO_ENV_MODE=$injected_env_mode
fi
if [[ -n ${injected_disable_cf//[[:space:]]/} ]]; then
  DISABLE_CLOUDFLARED_TUNNEL=$injected_disable_cf
fi
if [[ -n ${injected_data_dir//[[:space:]]/} ]]; then
  EGG_DATA_DIR=$injected_data_dir
fi
unset injected_token injected_relay injected_env_mode injected_disable_cf injected_data_dir
export -n EGG_INTERNAL_RELAY_SECRET
export YUNMAO_ENV_MODE="${YUNMAO_ENV_MODE:-prod}"
export DISABLE_CLOUDFLARED_TUNNEL="${DISABLE_CLOUDFLARED_TUNNEL:-0}"

tunnel_disabled() {
  local mode="${YUNMAO_ENV_MODE:-prod}"
  local flag="${DISABLE_CLOUDFLARED_TUNNEL:-0}"
  mode="${mode,,}"
  flag="${flag,,}"
  [[ "$mode" == "staging" || "$flag" == "1" || "$flag" == "true" || "$flag" == "yes" || "$flag" == "on" ]]
}

if [[ -z ${EGG_DATA_DIR:-} ]]; then
  export EGG_DATA_DIR="$ROOT_DIR/data"
elif [[ "$EGG_DATA_DIR" != /* ]]; then
  export EGG_DATA_DIR="$ROOT_DIR/${EGG_DATA_DIR#./}"
fi
LOG_DIR="$EGG_DATA_DIR/logs"
PID_DIR="$EGG_DATA_DIR/pids"
BACKUP_DIR="$EGG_DATA_DIR/backups"
URL_FILE="$ROOT_DIR/cloudflared/current-url.txt"
mkdir -p -m 700 "$BACKUP_DIR" "$PID_DIR" "$LOG_DIR"
chmod 700 "$BACKUP_DIR" "$PID_DIR"
export AISTUDIO_DATA_DIR="$EGG_DATA_DIR/aistudio"
export AISTUDIO_ACCOUNTS_DIR="$AISTUDIO_DATA_DIR/accounts"
export AISTUDIO_STATS_FILE="$AISTUDIO_DATA_DIR/stats.json"
export AISTUDIO_ROTATOR_STATE_FILE="$AISTUDIO_DATA_DIR/rotator_state.json"
export AISTUDIO_CONFIG_FILE="$AISTUDIO_DATA_DIR/config.yaml"
export AISTUDIO_PORT="${AISTUDIO_PORT:-8080}" AISTUDIO_HOST=127.0.0.1
export GATEWAY_PORT="${GATEWAY_PORT:-3001}" GATEWAY_HOST=127.0.0.1
export GATEWAY_BIND_HOST=127.0.0.1 AISTUDIO_BIND_HOST=127.0.0.1
export GATEWAY_GRACE="${GATEWAY_GRACE:-60}"
export GATEWAY_UPSTREAM="http://127.0.0.1:$AISTUDIO_PORT"
export GOMEMLIMIT="${GOMEMLIMIT:-48MiB}"
PY="$ROOT_DIR/.venv/bin/python"
AI_PY="$ROOT_DIR/aistudio-api/.venv/bin/python"
[[ -x "$AI_PY" ]] || AI_PY="$PY"
components=(mihomo aistudio gateway cloudflared)
declare -A urls=(
  [mihomo]="http://127.0.0.1:9090/version"
  [aistudio]="$GATEWAY_UPSTREAM/health"
  [gateway]="http://127.0.0.1:$GATEWAY_PORT/api/portal/gate"
  [cloudflared]="http://127.0.0.1:20241/metrics"
)
declare -A grace=([mihomo]=30 [aistudio]=45 [gateway]=30 [cloudflared]=30)
declare -A started=() failures=()
unset TUNNEL_TOKEN CLOUDFLARE_PEER_TUNNEL_TOKEN GATEWAY_PEER_SECRET
RESOLVED_CF_TOKEN="${CLOUDFLARE_TUNNEL_TOKEN:-}"
if tunnel_disabled; then
  # Physical staging/no-tunnel fence: never expose or keep any tunnel token in memory.
  unset CLOUDFLARE_TUNNEL_TOKEN RESOLVED_CF_TOKEN
  RESOLVED_CF_TOKEN=""
  AUTO_QUICK_TUNNEL=0
fi
export -n CLOUDFLARE_TUNNEL_TOKEN RESOLVED_CF_TOKEN
MODE=Disabled

resolve_tunnel() {
  if tunnel_disabled; then
    RESOLVED_CF_TOKEN=""
    AUTO_QUICK_TUNNEL=0
    MODE="Disabled (staging/no-tunnel)"
    return 0
  fi
  local db="${GATEWAY_DB_PATH:-$EGG_DATA_DIR/gateway/egg_relay.db}"
  if [[ -z ${RESOLVED_CF_TOKEN//[[:space:]]/} && -f "$db" ]]; then
    if ! RESOLVED_CF_TOKEN="$("$PY" - "$db" <<'PYTHON'
import sqlite3, sys
from pathlib import Path

with sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True) as db:
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'").fetchone():
        settings = dict(db.execute("SELECT key, value FROM system_settings WHERE key IN ('tunnel_mode','tunnel_token')"))
        if settings.get("tunnel_mode", "").strip() == "named":
            print(settings.get("tunnel_token", "").strip())
PYTHON
)"; then
      echo "Cannot read tunnel settings; refusing automatic Quick Tunnel fallback." >&2
      MODE="Configuration error"
      return 0
    fi
  fi
  if [[ -n ${RESOLVED_CF_TOKEN//[[:space:]]/} ]]; then
    MODE="Named Tunnel"
  elif [[ ${AUTO_QUICK_TUNNEL:-0} != 0 ]]; then
    MODE="Quick Tunnel"
  fi
}

tunnel_standby() {
  tunnel_disabled || [[ -f "$PID_DIR/tunnel.desired" && $(tr -d '[:space:]' < "$PID_DIR/tunnel.desired" 2>/dev/null) == "standby" ]]
}

enabled() {
  case "$1" in
    mihomo) [[ -x "$ROOT_DIR/bin/mihomo" ]] ;;
    aistudio) [[ -f "$ROOT_DIR/aistudio-api/main.py" ]] ;;
    gateway|watchdog) return 0 ;;
    cloudflared) ! tunnel_disabled && [[ -x "$ROOT_DIR/bin/cloudflared" && "$MODE" == *Tunnel ]] && ! tunnel_standby ;;
    *) return 1 ;;
  esac
}

# Match the Linux process start tick as well as its PID after a container restart.
process_tick() {
  local stat
  IFS= read -r stat 2>/dev/null < "/proc/$1/stat" || return 1
  stat=${stat##*) }
  [[ $stat != Z* ]] || return 1
  set -- $stat
  echo "${20}"
}

running() {
  local name=$1 pid tick
  [[ -s "$PID_DIR/$name.pid" ]] || return 1
  pid=$(<"$PID_DIR/$name.pid")
  [[ $pid =~ ^[1-9][0-9]*$ && $pid != 1 ]] && kill -0 "$pid" 2>/dev/null || return 1
  tick=$(process_tick "$pid") || return 1
  [[ ! -f "$PID_DIR/$name.tick" || $(<"$PID_DIR/$name.tick") == "$tick" ]]
}

record_pid() {
  local name=$1 pid=$2 tick
  tick=$(process_tick "$pid") || return 1
  echo "$tick" > "$PID_DIR/$name.tick.$$" && mv -f "$PID_DIR/$name.tick.$$" "$PID_DIR/$name.tick" &&
    echo "$pid" > "$PID_DIR/$name.pid.$$" && mv -f "$PID_DIR/$name.pid.$$" "$PID_DIR/$name.pid"
}

matches_mihomo() {
  local proc=/proc/$1 field real effective rest self_real='' self_effective=''
  local -a argv
  # Read at most four NUL-delimited arguments so even an empty extra argument fails.
  mapfile -d '' -t -n 4 argv 2>/dev/null < "$proc/cmdline" || return 1
  [[ ${#argv[@]} == 3 && ${argv[0]} == "$ROOT_DIR/bin/mihomo" &&
     ${argv[1]} == -d && ${argv[2]} == "$EGG_DATA_DIR/mihomo" ]] || return 1
  # proot -0 can emulate root. Compare the kernel's real and effective UIDs.
  while read -r field real effective rest; do
    [[ $field == Uid: ]] || continue
    self_real=$real
    self_effective=$effective
    break
  done 2>/dev/null < /proc/self/status || return 1
  [[ $self_real =~ ^[0-9]+$ && $self_effective =~ ^[0-9]+$ ]] || return 1
  while read -r field real effective rest; do
    if [[ $field == Uid: ]]; then
      [[ $real == "$self_real" && $effective == "$self_effective" ]]
      return
    fi
  done 2>/dev/null < "$proc/status"
  return 1
}

cleanup_orphan_mihomo() {
  local proc pid tick i active=''
  if running mihomo; then active=$(<"$PID_DIR/mihomo.pid"); fi
  for proc in /proc/[0-9]*; do
    pid=${proc##*/}
    [[ $pid != 1 && $pid != "$active" ]] || continue
    # An upgrade can unlink the running executable. Filter by argv and UIDs
    # before spawning a tick check, then recheck the match between start ticks.
    matches_mihomo "$pid" || continue
    tick=$(process_tick "$pid") || continue
    matches_mihomo "$pid" && [[ $(process_tick "$pid") == "$tick" ]] || continue
    kill -TERM "$pid" 2>/dev/null || continue
    echo "[stop] orphan mihomo PID $pid"
    # Give the old listener time to release its ports before starting a replacement.
    for ((i=0; i<20; i++)); do
      [[ $(process_tick "$pid") == "$tick" ]] || break
      sleep 0.1
    done
    if matches_mihomo "$pid" && [[ $(process_tick "$pid") == "$tick" ]]; then
      kill -KILL "$pid" 2>/dev/null || :
    fi
  done
}

start_one() {
  local name=$1
  local -a command
  if [[ $name == mihomo ]]; then cleanup_orphan_mihomo; fi
  if [[ $name == cloudflared ]] && tunnel_disabled; then return 0; fi
  enabled "$name" || return 0
  if [[ $cmd != systemd-run-unit ]]; then running "$name" && return 0; fi
  case "$name" in
    mihomo) command=("$ROOT_DIR/bin/mihomo" -d "$EGG_DATA_DIR/mihomo") ;;
    aistudio)
      local -x AISTUDIO_API_KEY="${AISTUDIO_API_KEY:-${GATEWAY_UPSTREAM_API_KEY:-}}"
      local -x AISTUDIO_API_KEYS="${AISTUDIO_API_KEYS:-}"
      local -x EGG_INTERNAL_RELAY_SECRET="${EGG_INTERNAL_RELAY_SECRET:-}"
      if [[ $cmd == systemd-run-unit ]]; then
        cd "$ROOT_DIR/aistudio-api"
        record_pid aistudio "$$"
        exec "$AI_PY" main.py server --port "$AISTUDIO_PORT"
      fi
      command=(bash -c 'cd "$1" && exec "$2" main.py server --port "$3"' _ "$ROOT_DIR/aistudio-api" "$AI_PY" "$AISTUDIO_PORT")
      ;;
    gateway)
      local _cf_tok=""
      if ! tunnel_disabled; then _cf_tok="${CLOUDFLARE_TUNNEL_TOKEN:-}"; fi
      local -x CLOUDFLARE_TUNNEL_TOKEN="$_cf_tok"
      local -x EGG_INTERNAL_RELAY_SECRET="${EGG_INTERNAL_RELAY_SECRET:-}"
      command=("$PY" "$ROOT_DIR/gateway/gateway.py")
      ;;
    cloudflared)
      if tunnel_disabled; then return 0; fi
      command=("$ROOT_DIR/bin/cloudflared" tunnel --no-autoupdate --protocol http2 --edge-ip-version 4 --metrics 127.0.0.1:20241)
      if [[ $MODE == "Named Tunnel" ]]; then
        rm -f "$URL_FILE" "$PID_DIR/quick.offset"
        local -x TUNNEL_TOKEN="$RESOLVED_CF_TOKEN"
        command+=(run)
      else
        rm -f "$URL_FILE"
        mkdir -p "$ROOT_DIR/cloudflared"
        # Only parse URLs printed by this launch, never a previous tunnel.
        stat -c %s "$LOG_DIR/cloudflared.log" 2>/dev/null > "$PID_DIR/quick.offset" || echo 0 > "$PID_DIR/quick.offset"
        command+=(--url "http://127.0.0.1:$GATEWAY_PORT")
      fi
      ;;
  esac
  if [[ $cmd == systemd-run-unit ]]; then
    record_pid "$name" "$$"
    exec "${command[@]}"
  fi
  # Neither the CLI lock nor the watchdog lock may follow a long-lived child.
  nohup "${command[@]}" 6>&- 8>&- 9>&- </dev/null >> "$LOG_DIR/$name.log" 2>&1 &
  local pid=$!
  started[$name]=$SECONDS
  failures[$name]=0
  record_pid "$name" "$pid" || { echo "$name exited during launch" >&2; return 0; }
  echo "[start] $name PID $pid"
}

publish_quick_url() {
  if tunnel_disabled; then return 0; fi
  local offset url
  [[ $MODE == "Quick Tunnel" && -f "$PID_DIR/quick.offset" ]] || return 0
  offset=$(<"$PID_DIR/quick.offset")
  url=$(tail -c "+$((offset+1))" "$LOG_DIR/cloudflared.log" | grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -n 1) || return 0
  [[ -n $url ]] || return 0
  echo "$url" > "$URL_FILE"
  rm -f "$PID_DIR/quick.offset"
  echo "Public portal: $url/portal"
}

stop_one() {
  local name=$1 pid i attempts=60
  [[ $name != gateway ]] || attempts=260
  if running "$name"; then
    pid=$(<"$PID_DIR/$name.pid")
    kill -TERM "$pid" 2>/dev/null || true
    for ((i=0; i<attempts; i++)); do
      running "$name" || break
      sleep 0.25
    done
    if running "$name"; then
      kill -KILL "$pid" 2>/dev/null || true
      for ((i=0; i<20; i++)); do
        running "$name" || break
        sleep 0.1
      done
      if running "$name"; then echo "Failed to stop $name" >&2; return 1; fi
    fi
    echo "[stop] $name PID $pid"
  fi
  rm -f "$PID_DIR/$name.pid" "$PID_DIR/$name.tick"
  if [[ $name == mihomo ]]; then cleanup_orphan_mihomo; fi
}

probe() {
  local code
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 4 --noproxy '*' "${urls[$1]}" 2>/dev/null) || :
  echo "${code:-000}"
}

rotate_logs() {
  local log size
  for log in "$LOG_DIR"/*.log; do
    [[ -f $log && ! -L $log ]] || continue
    size=$(stat -c %s "$log") || continue
    (( size > 20971520 )) || continue
    if [[ -f $log.1 ]]; then mv -f "$log.1" "$log.2" || continue; fi
    cp -- "$log" "$log.1" && : > "$log"
  done
}

backup_if_due() (
  exec 7>"$PID_DIR/backup.lock"
  flock -n 7 || exit 0
  shopt -s nullglob
  local -a files=("$BACKUP_DIR"/auto-*.tar.gz)
  local file now archive tmp i
  now=$(date +%s)
  for file in "${files[@]}"; do
    [[ -s "$file" ]] || continue
    (( now - $(stat -c %Y "$file") >= 86400 )) || exit 0
  done
  archive="$BACKUP_DIR/auto-$(date +%Y%m%d-%H%M%S).tar.gz"
  tmp="$BACKUP_DIR/.pending-${archive##*/}"
  if EGG_DATA_DIR="$EGG_DATA_DIR" bash "$ROOT_DIR/scripts/linux/migrate.sh" export "$tmp" &&
     [[ -s "$tmp" ]] && chmod 600 "$tmp" && mv "$tmp" "$archive"; then
    echo "[backup] ${archive##*/}"
    files=("$BACKUP_DIR"/auto-*.tar.gz)
    for ((i=0; i<${#files[@]}-7; i++)); do rm -f -- "${files[i]}"; done
  else
    echo "[backup] export failed" >&2
    rm -f -- "$tmp"
  fi
)

unit() { echo "${SYSTEMD_PREFIX}-${1//_/-}.service"; }

main_pid() {
  systemctl show -p MainPID --value "$(unit "$1")"
}

sync_pid() {
  local name=$1 pid
  pid=$(main_pid "$name") || return 1
  [[ $pid =~ ^[1-9][0-9]*$ && $pid != 1 ]] || return 1
  if ! running "$name" || [[ $(<"$PID_DIR/$name.pid") != "$pid" ]]; then
    record_pid "$name" "$pid" || return 1
  fi
  if [[ ${last_pid[$name]:-} != "$pid" ]]; then
    last_pid[$name]=$pid
    started[$name]=$SECONDS
    failures[$name]=0
  fi
}

watchdog() {
  local managed=0
  local -A last_pid=()
  if [[ ${YUNMA_SYSTEMD_MANAGED:-0} == 1 ]] || systemd_managed; then
    detect_systemd_target || true
    managed=1
  fi
  exec 9>"$PID_DIR/watchdog.lock"
  flock -n 9 || exit 0
  local name interval threshold sleeper next_maintenance=0 stopping=0 backup_pid=''
  trap 'stopping=1' TERM INT
  trap 'rm -f "$PID_DIR/watchdog.pid" "$PID_DIR/watchdog.tick"' EXIT
  record_pid watchdog "$$"
  for name in "${components[@]}"; do
    started[$name]=$SECONDS
    failures[$name]=0
  done
  # A failed maintenance operation must not take down supervision.
  set +e
  while (( !stopping )); do
    interval=$((SECONDS+5))
    if [[ -n $backup_pid ]] && ! kill -0 "$backup_pid" 2>/dev/null; then
      wait "$backup_pid" || :
      backup_pid=''
    fi
    if (( managed )) && tunnel_standby; then
      if systemctl is-active --quiet "$(unit cloudflared)"; then
        control stop "$(unit cloudflared)"
      fi
    elif tunnel_standby && running cloudflared; then
      echo "[standby] parking public cloudflared"
      stop_one cloudflared || true
    fi
    if (( !managed )); then
      exec 6>"$PID_DIR/reload.lock"
      flock 6
    fi
    for name in "${components[@]}"; do
      (( stopping )) && break
      enabled "$name" || continue
      if (( managed )); then
        if ! sync_pid "$name"; then
          if [[ $name == cloudflared ]] && ! systemctl is-failed --quiet "$(unit "$name")"; then
            control start "$(unit "$name")"
          else
            control restart "$(unit "$name")"
          fi
          continue
        fi
      elif ! running "$name"; then
        start_one "$name"
        continue
      fi
      (( SECONDS - started[$name] > grace[$name] )) || continue
      if [[ $(probe "$name") != 000 ]]; then
        failures[$name]=0
        continue
      fi
      threshold=3
      [[ $name == cloudflared ]] && threshold=6
      failures[$name]=$((failures[$name]+1))
      echo "[health] $name HTTP 000 (${failures[$name]}/$threshold)"
      if (( failures[$name] >= threshold && !stopping )); then
        if (( managed )); then
          control restart "$(unit "$name")"
        else
          stop_one "$name" && (( !stopping )) && start_one "$name"
        fi
      fi
    done
    (( stopping )) && break
    if (( !managed )); then exec 6>&-; fi
    publish_quick_url
    if (( SECONDS >= next_maintenance )); then
      next_maintenance=$((SECONDS+600))
      rotate_logs
      if [[ -z $backup_pid ]] && ! tunnel_disabled; then
        backup_if_due 9>&- </dev/null &
        backup_pid=$!
      fi
    fi
    (( stopping )) && break
    interval=$((interval-SECONDS))
    (( interval > 0 )) || interval=1
    sleep "$interval" 9>&- &
    sleeper=$!
    wait "$sleeper" || kill "$sleeper" 2>/dev/null
  done
  if [[ -n $backup_pid ]]; then wait "$backup_pid" || :; fi
}

prepare_data() {
  mkdir -p "$AISTUDIO_DATA_DIR" "$EGG_DATA_DIR/mihomo"
  if [[ ! -f "$AISTUDIO_CONFIG_FILE" && -f "$ROOT_DIR/aistudio-api/config.yaml" ]]; then
    cp "$ROOT_DIR/aistudio-api/config.yaml" "$AISTUDIO_CONFIG_FILE"
  fi
}

start_stack() {
  local name i
  prepare_data
  if [[ $MODE == "Named Tunnel" ]] || tunnel_disabled; then
    rm -f "$URL_FILE" "$PID_DIR/quick.offset"
  fi
  if running watchdog; then
    echo "Watchdog already running. Use restart to reload configuration."
    return 0
  fi
  for name in "${components[@]}"; do start_one "$name"; done
  echo "Tunnel: $MODE"
  # Forward an externally supplied token to the supervisor, never on argv.
  local _cf_tok=""
  if ! tunnel_disabled; then _cf_tok="${CLOUDFLARE_TUNNEL_TOKEN:-}"; fi
  local -x CLOUDFLARE_TUNNEL_TOKEN="$_cf_tok"
  local -x EGG_INTERNAL_RELAY_SECRET="${EGG_INTERNAL_RELAY_SECRET:-}"
  nohup bash "$SCRIPT" watchdog 8>&- </dev/null >> "$LOG_DIR/watchdog.log" 2>&1 &
  for ((i=0; i<100; i++)); do
    running watchdog && break
    sleep 0.1
  done
  running watchdog || { echo "Watchdog failed to start; check watchdog.log" >&2; return 1; }
  echo "[start] watchdog PID $(<"$PID_DIR/watchdog.pid")"
}

stop_stack() {
  local name
  stop_one watchdog
  # Never stop services while a supervisor can still start replacements.
  exec 9>"$PID_DIR/watchdog.lock"
  flock -w 20 9 || { echo "Watchdog still active, shutdown aborted." >&2; return 1; }
  for name in cloudflared gateway aistudio mihomo; do stop_one "$name"; done
  exec 9>&-
}

check_units() {
  local name code failed=0
  for name in "${components[@]}" watchdog; do
    if ! enabled "$name"; then
      if [[ $name == cloudflared && $MODE == "Configuration error" ]]; then failed=1; fi
      continue
    fi
    if ! running "$name" || [[ $(<"$PID_DIR/$name.pid") != "$(main_pid "$name")" ]]; then
      failed=1
    elif [[ $1 == health && $name != watchdog ]]; then
      code=$(probe "$name")
      [[ $code =~ ^[234][0-9][0-9]$ ]] || failed=1
    fi
  done
  return "$failed"
}

case "$cmd" in
  systemd-run-unit|systemd-check-enabled|systemd-cleanup-pid)
    name=${2:-}
    case "$name" in mihomo|aistudio|gateway|cloudflared|watchdog) ;; *) exit 2 ;; esac
    if [[ $cmd == systemd-cleanup-pid ]]; then
      running "$name" || rm -f "$PID_DIR/$name.pid" "$PID_DIR/$name.tick"
      if [[ $name == mihomo ]]; then cleanup_orphan_mihomo; fi
      exit 0
    fi
    resolve_tunnel
    if [[ $cmd == systemd-check-enabled ]]; then enabled "$name"; exit; fi
    enabled "$name" || exit 0
    # A daemon invoking this CLI later must go through the public bridge.
    unset YUNMA_SYSTEMD_INTERNAL
    exec >>"$LOG_DIR/$name.log" 2>&1
    case "$name" in
      watchdog) watchdog; exit ;;
      mihomo) mkdir -p "$EGG_DATA_DIR/mihomo" ;;
      aistudio) prepare_data ;;
    esac
    start_one "$name"
    exit ;;
  systemd-wait|systemd-status|systemd-verify|watchdog) ;;
  *)
    exec 8>"$PID_DIR/stack.lock"
    flock -w 160 8 || { echo "Stack operation already in progress" >&2; exit 1; } ;;
esac
if [[ $cmd != stop ]]; then resolve_tunnel; fi
case "$cmd" in
  start) start_stack ;;
  watchdog) watchdog ;;
  stop) stop_stack ;;
  restart) stop_stack; start_stack ;;
  reload-app)
    exec 6>"$PID_DIR/reload.lock"
    flock -w 95 6
    stop_one gateway
    stop_one aistudio
    prepare_data
    start_one aistudio
    start_one gateway ;;
  status|systemd-status|systemd-wait|systemd-verify)
    result=0
    if [[ $cmd != status ]]; then
      detect_systemd_target || true
      components=(mihomo aistudio gateway cloudflared)
      echo "Mode: systemd ($SYSTEMD_TARGET)"
      if [[ $cmd == systemd-wait || $cmd == systemd-verify ]]; then
        deadline=$((SECONDS+10))
        level=pid
        if [[ $cmd == systemd-verify ]]; then deadline=$((SECONDS+60)); level=health; fi
        until check_units "$level"; do
          if (( SECONDS >= deadline )); then
            echo "Timed out waiting for systemd $level checks" >&2
            result=1
            break
          fi
          sleep 0.25
        done
      fi
      systemctl show "$(unit aistudio)" -p MemoryCurrent -p MemoryHigh -p MemorySwapCurrent
    fi
    echo "Tunnel: $MODE"
    for name in "${components[@]}" watchdog; do
      if running "$name"; then
        echo "$name RUNNING (PID $(<"$PID_DIR/$name.pid"))"
      else
        echo "$name STOPPED"
      fi
      if [[ $name != watchdog ]]; then echo "  ${urls[$name]} HTTP $(probe "$name")"; fi
    done
    exit "$result"
    ;;
  *) echo "Usage: $0 {start|stop|restart|reload-app|status}" >&2; exit 1 ;;
esac
