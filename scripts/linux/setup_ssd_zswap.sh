#!/usr/bin/env bash
# For a single-disk Ubuntu/Debian VM without multipath or desktop devices.
set -euo pipefail
umask 077
die() { echo "ERROR: $*" >&2; exit 1; }
apply=0 dry=0 SWAP_GB=8
while (($#)); do
  case $1 in
    --help)
      echo "Usage: $0 [--dry-run|--apply] [--swap-gb N]"
      echo "Default: dry-run, 8 GiB. Apply disables multipathd, fwupd, udisks2 and ModemManager."
      exit ;;
    --apply) apply=1 ;;
    --dry-run) dry=1 ;;
    --swap-gb) SWAP_GB=${2:?missing size}; shift ;;
    *) die "Unknown option: $1" ;;
  esac
  shift
done
[[ $SWAP_GB =~ ^[1-9][0-9]{0,8}$ ]] || die "Expected positive integer GiB"
if (( dry )); then apply=0; fi
if (( apply && EUID )); then exec sudo -- bash "$0" --apply --swap-gb "$SWAP_GB"; fi

swap=/swapfile
stage=/swapfile.staging
params=/sys/module/zswap/parameters
debug=/sys/kernel/debug/zswap
tmpfiles=/etc/tmpfiles.d/99-yunma-zswap.conf
sysconf=/etc/sysctl.d/99-yunma-ssd-swap.conf
gib=1073741824
target=$((SWAP_GB*gib))
run() {
  printf '+ '; printf '%q ' "$@"; echo
  if (( apply )); then "$@"; fi
}
snapshot() {
  local file
  echo "========== $1 =========="
  free -m
  swapon --show
  for file in /proc/pressure/memory "$params"/* "$debug"/{stored_pages,pool_total_size}; do
    if [[ -f $file && -r $file ]]; then
      printf '%s: ' "$file"
      cat "$file" || echo unavailable
    fi
  done
}
active() { awk -v p="$1" '$1==p {found=1} END {exit !found}' /proc/swaps; }
# Keep KiB precision throughout. Re-read immediately before every swapoff.
measure() {
  local dev=$1
  mem=$(awk '$1=="MemAvailable:" {print $2}' /proc/meminfo)
  [[ $mem =~ ^[0-9]+$ ]] || die "No MemAvailable"
  read -r used other priority < <(awk -v dev="$dev" '
    NR==1 {next}
    $1==dev {used=$4; pri=$5; next}
    dev=="/dev/zram0" && $1 ~ /^\/dev\/zram/ {next}
    {other+=$3-$4}
    END {printf "%.0f %.0f %d\n", used,other,pri}' /proc/swaps)
}
guard() {
  local dev=$1 margin=$2 projected=${3:-0}
  measure "$dev"
  printf '%s MiB: MemAvailable=%d otherFree=%d projectedDelta=%d used=%d margin=%d\n' \
    "$dev" "$((mem/1024))" "$((other/1024))" "$((projected/1024))" "$((used/1024))" "$margin"
  if [[ $dev == /dev/zram0 ]]; then
    local mem_avail_mb=$((mem/1024)) swap_free_non_zram_mb=$(((other+projected)/1024)) zram_used_mb=$((used/1024))
    (( mem_avail_mb + swap_free_non_zram_mb > zram_used_mb + 256 )) ||
      die "WARNING: refusing swapoff /dev/zram0 (need more than 256 MiB spare). zram left enabled."
    return
  fi
  (( mem + other + projected > used + margin*1024 )) ||
    die "WARNING: refusing swapoff $dev (insufficient headroom, OOM risk). Leave active swap in place."
}
allocate() {
  local file=$1 size=$2 pri=$3
  if (( apply )); then
    (set -C; : > "$file") || die "Refusing to overwrite $file"
    if ! run fallocate -l "${size}G" "$file"; then
      run dd if=/dev/zero "of=$file" bs=1M "count=$((size*1024))" status=none
    fi
  else
    run fallocate -l "${size}G" "$file"
    echo "  fallback: dd if=/dev/zero of=$file bs=1M count=$((size*1024)) status=none"
  fi
  run chmod 600 "$file"
  run mkswap "$file"
  run swapon -p "$pri" "$file"
}
config() {
  local path=$1 body=$2
  printf 'Write %s (0644)\n%s\n' "$path" "$body"
  if (( apply )); then
    mkdir -p "$(dirname "$path")"
    printf '%s\n' "$body" | install -m 0644 /dev/stdin "$path"
  fi
}
if (( apply )); then
  exec 9>/run/yunma-swap.lock
  flock -n 9 || die "Another swap setup is running"
else
  echo "DRY RUN: projected capacity only. Apply rechecks live watermarks."
fi
for tool in flock getconf mktemp free swapon swapoff mkswap dd df stat awk sysctl systemctl install; do
  command -v "$tool" >/dev/null || die "Missing tool: $tool"
done
[[ -r /proc/swaps && -r /etc/fstab && -f /etc/fstab && ! -L /etc/fstab ]] || die "Check /proc/swaps and /etc/fstab"
if [[ -d $params ]]; then
  for key in compressor max_pool_percent enabled; do
    [[ -f $params/$key ]] || die "Missing zswap $key"
  done
fi
snapshot BEFORE
existing=0 allocated=0
[[ ! -L $swap ]] || die "Refusing symlink $swap"
if [[ -e $swap ]]; then
  [[ -f $swap && $(stat -c %h "$swap") == 1 && $(stat -c %u "$swap") == 0 ]] ||
    die "Expected a root-owned regular swap file with one link"
  allocated=$(stat -c %b "$swap")
  existing=$(stat -c %s "$swap")
  if ! active "$swap" && (( existing )); then
    # Check the swap signature without reading or replacing unrelated user data.
    sig=$(dd if="$swap" bs=1 skip="$(($(getconf PAGESIZE)-10))" count=10 status=none) ||
      die "Cannot inspect $swap. Run dry-run with sudo for a private inactive swapfile."
    [[ $sig == SWAPSPACE2 ]] || die "Refusing unrecognized file $swap"
  fi
fi
avail=$(df -B1 --output=avail / | awk 'NR==2 {print $1}')
[[ $avail =~ ^[0-9]+$ ]] || die "Cannot measure /"
echo "Root available=$avail bytes; existing=$existing; required total=$(((12+SWAP_GB)*gib))"
(( avail + existing >= (12+SWAP_GB)*gib )) || die "Insufficient disk space for swap and 12 GiB reserve"
if (( existing >= target )); then
  (( avail >= 12*gib )) || die "Existing swap leaves less than 12 GiB free"
else
  (( avail + allocated*512 >= target+12*gib )) ||
    die "Insufficient actual allocated blocks to reclaim"
fi
entry='/swapfile none swap sw,pri=50 0 0'
fstab=$(awk -v entry="$entry" '
  $1=="/swapfile" {if ($3!="swap") exit 1; if (!seen++) print entry; next}
  {print}
  END {if (!seen) print entry}' /etc/fstab) || die "Unexpected /swapfile use in fstab"
measure "$swap"
old_active=0 staging=0 delta=0
if active "$swap"; then old_active=1; fi
if (( existing >= target )); then
  run chmod 600 "$swap"
  if (( old_active && priority != 50 )); then
    guard "$swap" 128
    run swapoff "$swap"
  fi
  if (( !old_active || priority != 50 )); then run swapon -p 50 "$swap"; fi
  if (( !old_active )); then delta=$((existing/1024-4)); fi
else
  delta=$((target/1024-4))
  if (( old_active )); then
    delta=$(((target-existing)/1024))
    bonus=0
    if (( used > 0 && mem < used + 192*1024 )); then
      [[ ! -e $stage && ! -L $stage ]] || die "Inspect existing $stage before retrying"
      staging=1
      bonus=$((1024*1024-4))
    fi
    guard "$swap" 128 "$bonus"
    if (( staging )); then allocate "$stage" 1 40; fi
    if (( apply )); then guard "$swap" 128; fi
    run swapoff "$swap"
  fi
  if [[ -e $swap ]]; then run rm -f "$swap"; fi
  allocate "$swap" "$SWAP_GB" 50
  if (( staging )); then
    if (( apply )); then guard "$stage" 128; else echo "Require live headroom > staging used + 128 MiB"; fi
    run swapoff "$stage"
    run rm -f "$stage"
  fi
fi
echo "Ensure exactly one fstab entry: $entry"
if (( apply )) && [[ $(</etc/fstab) != "$fstab" ]]; then
  tmp=$(mktemp /etc/.fstab.yunma.XXXXXX)
  trap 'rm -f "$tmp"' EXIT
  cp -p /etc/fstab "$tmp"
  printf '%s\n' "$fstab" > "$tmp"
  mv -f "$tmp" /etc/fstab
  trap - EXIT
fi

if [[ -d $params ]]; then
  selected=''
  for alg in zstd lz4 lzo; do
    if (( !apply )); then
      echo "Try $params/compressor <- $alg (stop on first success)"
      selected='<first successful compressor>'
    elif [[ $(<"$params/compressor") == "$alg" ]] || printf '%s\n' "$alg" > "$params/compressor"; then
      selected=$alg
      break
    fi
  done
  [[ -n $selected ]] || die "No supported zswap compressor"
  rules="w $params/compressor - - - - $selected"
  keys=(max_pool_percent=10)
  if [[ -f $params/shrinker_enabled ]]; then keys+=(shrinker_enabled=Y); fi
  keys+=(enabled=Y)
  for pair in "${keys[@]}"; do
    path=$params/${pair%=*}
    value=${pair#*=}
    echo "$path <- $value"
    if (( apply )); then printf '%s\n' "$value" > "$path"; fi
    rules+=$'\n'"w $path - - - - $value"
  done
  config "$tmpfiles" "$rules"
else
  echo "zswap unavailable; using SSD swap only"
fi
config "$sysconf" 'vm.swappiness=35
vm.page-cluster=0
vm.vfs_cache_pressure=100'
run sysctl -p "$sysconf"

if active /dev/zram0; then
  if (( apply )); then delta=0; fi
  guard /dev/zram0 256 "$delta"
  run swapoff /dev/zram0
  run zramctl --reset /dev/zram0 2>/dev/null || true
  run systemctl disable --now zramswap.service dev-zram0.swap 2>/dev/null || true
else
  run systemctl disable --now zramswap.service 2>/dev/null || true
fi
run systemctl disable --now multipathd.service multipathd.socket fwupd.service fwupd-refresh.timer udisks2.service ModemManager.service 2>/dev/null || true
snapshot AFTER
