"""Built-in VPS & container (cgroup v2 / v1) telemetry, service health checks, and log tailing.

Accurately distinguishes container quotas (e.g. Altare LXC/Docker cgroup v2 `1.25 vCPU / 4096 MB`)
from shared physical host stats (`32 cores / 177 GB`) so CPU % and Memory match the VPS panel 1:1,
while seamlessly falling back to `psutil` on bare-metal / KVM virtual machines and Windows.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from .db import get_data_dir

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore[assignment]

_TELEMETRY_LOCK = threading.Lock()
_LAST_NET: tuple[float, int, int] | None = None
_LAST_CGROUP_CPU: tuple[float, int] | None = None
_START_TIME = time.time()

# Physical sanity ceiling above which memory.max means "unlimited"
_UNBOUNDED_MEM_THRESHOLD = 1 << 50  # 1 PiB


def _read_text_quiet(path: str | Path) -> str | None:
    try:
        p = Path(path)
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        pass
    return None


def read_cgroup_cpu_quota_cores(cgroup_root: str | Path = "/sys/fs/cgroup") -> float | None:
    """Return effective container CPU quota in cores (e.g. 1.25 for `125000 100000`), or None if unconstrained."""
    root = Path(cgroup_root)
    # 1. cgroup v2: `cpu.max` -> "<quota_us|max> <period_us>"
    v2_max = _read_text_quiet(root / "cpu.max")
    if v2_max:
        parts = v2_max.split()
        if len(parts) >= 2 and parts[0] != "max":
            try:
                quota = float(parts[0])
                period = float(parts[1])
                if quota > 0 and period > 0:
                    return round(quota / period, 2)
            except ValueError:
                pass
    # 2. cgroup v1: `cpu/cpu.cfs_quota_us` & `cpu/cpu.cfs_period_us`
    v1_quota = _read_text_quiet(root / "cpu" / "cpu.cfs_quota_us")
    v1_period = _read_text_quiet(root / "cpu" / "cpu.cfs_period_us")
    if v1_quota and v1_period:
        try:
            q = float(v1_quota)
            p = float(v1_period)
            if q > 0 and p > 0:
                return round(q / p, 2)
        except ValueError:
            pass
    return None


def read_cgroup_cpu_usage_ns(cgroup_root: str | Path = "/sys/fs/cgroup") -> int | None:
    """Return cumulative container CPU usage in nanoseconds from cgroup v2 or v1."""
    root = Path(cgroup_root)
    # 1. cgroup v2: `cpu.stat` -> `usage_usec <int>`
    v2_stat = _read_text_quiet(root / "cpu.stat")
    if v2_stat:
        for line in v2_stat.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "usage_usec":
                try:
                    return int(parts[1]) * 1000
                except ValueError:
                    pass
    # 2. cgroup v1: `cpuacct/cpuacct.usage` (already in nanoseconds)
    v1_usage = _read_text_quiet(root / "cpuacct" / "cpuacct.usage")
    if v1_usage:
        try:
            return int(v1_usage)
        except ValueError:
            pass
    return None


def read_cgroup_memory_bytes(cgroup_root: str | Path = "/sys/fs/cgroup") -> tuple[int, int] | None:
    """Return `(working_set_used_bytes, limit_bytes)` when running inside a memory-limited cgroup.

    Subtracts reclaimable `inactive_file` page cache (same working-set formula used by Kubernetes,
    Docker stats, and Pterodactyl/Altare panels) so cached files don't masquerade as memory leaks.
    """
    root = Path(cgroup_root)
    # 1. cgroup v2
    v2_max_raw = _read_text_quiet(root / "memory.max")
    v2_cur_raw = _read_text_quiet(root / "memory.current")
    if v2_max_raw and v2_max_raw != "max" and v2_cur_raw:
        try:
            limit_b = int(v2_max_raw)
            cur_b = int(v2_cur_raw)
            if 0 < limit_b < _UNBOUNDED_MEM_THRESHOLD:
                inactive_file = 0
                v2_stat = _read_text_quiet(root / "memory.stat")
                if v2_stat:
                    for line in v2_stat.splitlines():
                        parts = line.split()
                        if len(parts) == 2 and parts[0] == "inactive_file":
                            inactive_file = max(0, int(parts[1]))
                            break
                working_set = max(0, cur_b - inactive_file)
                return working_set, limit_b
        except ValueError:
            pass

    # 2. cgroup v1
    v1_lim_raw = _read_text_quiet(root / "memory" / "memory.limit_in_bytes")
    v1_cur_raw = _read_text_quiet(root / "memory" / "memory.usage_in_bytes")
    if v1_lim_raw and v1_cur_raw:
        try:
            limit_b = int(v1_lim_raw)
            cur_b = int(v1_cur_raw)
            if 0 < limit_b < _UNBOUNDED_MEM_THRESHOLD:
                inactive_file = 0
                v1_stat = _read_text_quiet(root / "memory" / "memory.stat")
                if v1_stat:
                    for line in v1_stat.splitlines():
                        parts = line.split()
                        if len(parts) == 2 and parts[0] == "total_inactive_file":
                            inactive_file = max(0, int(parts[1]))
                            break
                working_set = max(0, cur_b - inactive_file)
                return working_set, limit_b
        except ValueError:
            pass
    return None


def _sample_cgroup_cpu_percent(quota_cores: float, cgroup_root: str | Path = "/sys/fs/cgroup") -> tuple[float, float] | None:
    """Compute `(normalized_0_to_100_pct, raw_panel_pct)` for the container's own cgroup processes.

    - `raw_panel_pct`: single-core equivalent % (`0% .. quota_cores*100%`, matching Altare's `0.57% of 125% CPU`).
    - `normalized_pct`: share of allocated container CPU budget (`0% .. 100%`).
    """
    global _LAST_CGROUP_CPU
    u1 = read_cgroup_cpu_usage_ns(cgroup_root)
    if u1 is None:
        return None
    t1 = time.monotonic()

    with _TELEMETRY_LOCK:
        prev = _LAST_CGROUP_CPU
        if prev is not None and 0.15 <= (t1 - prev[0]) <= 120.0 and u1 >= prev[1]:
            dt_ns = (t1 - prev[0]) * 1_000_000_000.0
            du_ns = float(u1 - prev[1])
            _LAST_CGROUP_CPU = (t1, u1)
        else:
            _LAST_CGROUP_CPU = None

    if prev is None or not (0.15 <= (t1 - prev[0]) <= 120.0 and u1 >= prev[1]):
        # Cold-start first call: take a fast 80ms micro-sample so even the first render is accurate
        time.sleep(0.08)
        u2 = read_cgroup_cpu_usage_ns(cgroup_root)
        t2 = time.monotonic()
        if u2 is None or t2 <= t1:
            return None
        with _TELEMETRY_LOCK:
            _LAST_CGROUP_CPU = (t2, u2)
        dt_ns = (t2 - t1) * 1_000_000_000.0
        du_ns = float(max(0, u2 - u1))

    raw_single_core_pct = (du_ns / max(1.0, dt_ns)) * 100.0
    effective_cores = max(0.05, quota_cores)
    norm_pct = min(100.0, max(0.0, raw_single_core_pct / effective_cores))
    return round(norm_pct, 2), round(max(0.0, raw_single_core_pct), 2)


_LATEST_SNAPSHOT: tuple[float, dict[str, Any]] | None = None
_SAMPLE_LOCK = threading.Lock()
_SAMPLER: threading.Thread | None = None


def _sample_if_due(max_age: float):
    global _LATEST_SNAPSHOT
    with _SAMPLE_LOCK:
        snap = _LATEST_SNAPSHOT
        if not snap or not 0 <= time.time() - snap[0] <= max_age:
            metrics = _collect_vps_metrics()
            _LATEST_SNAPSHOT = snap = (time.time(), metrics)
        return snap


def _sampler_loop():
    while True:
        time.sleep(5.0)
        try:
            _sample_if_due(4.9)
        except Exception:
            # A transient failure reading the host must not stop subsequent samples.
            continue


def ensure_sampler_started():
    global _SAMPLER
    with _SAMPLE_LOCK:
        if _SAMPLER is None or not _SAMPLER.is_alive():
            _SAMPLER = threading.Thread(target=_sampler_loop, name="vps-sampler", daemon=True)
            _SAMPLER.start()


def get_vps_metrics() -> dict[str, Any]:
    _, metrics = _sample_if_due(8.0)
    ensure_sampler_started()
    return dict(metrics, load_avg=list(metrics.get("load_avg", [])),
                gateway_uptime_sec=int(time.time() - _START_TIME))


def _collect_vps_metrics() -> dict[str, Any]:
    """Return real-time VPS/container CPU, memory, disk, network rate, and uptime telemetry."""
    global _LAST_NET
    now = time.time()
    host_cores = os.cpu_count() or 1
    cg_quota_cores = read_cgroup_cpu_quota_cores()
    effective_cores: int | float = (
        int(cg_quota_cores) if (cg_quota_cores is not None and cg_quota_cores.is_integer()) else (cg_quota_cores or host_cores)
    )

    out: dict[str, Any] = {
        "hostname": platform.node(),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "is_container_quota": cg_quota_cores is not None,
        "gateway_uptime_sec": int(now - _START_TIME),
        "cpu_percent": 0.0,
        "cpu_raw_percent": 0.0,
        "cpu_quota_percent": int(round(float(cg_quota_cores) * 100)) if cg_quota_cores else 100,
        "cpu_cores": effective_cores,
        "host_cpu_cores": host_cores,
        "load_avg": [],
        "mem_used_mb": 0,
        "mem_total_mb": 0,
        "mem_percent": 0.0,
        "disk_used_gb": 0.0,
        "disk_total_gb": 0.0,
        "disk_percent": 0.0,
        "net_rx_kbps": 0.0,
        "net_tx_kbps": 0.0,
        "net_rx_total_mb": 0.0,
        "net_tx_total_mb": 0.0,
        "boot_uptime_sec": 0,
    }

    # 1. CPU: prefer container cgroup usage (isolates own processes from noisy physical host neighbors)
    cg_cpu = _sample_cgroup_cpu_percent(float(effective_cores)) if cg_quota_cores is not None else None
    if cg_cpu is not None:
        norm_pct, raw_pct = cg_cpu
        # Match Altare / Pterodactyl panel display convention (`raw_pct` of `125%` CPU) while keeping 0..100 normalized available
        out["cpu_percent"] = raw_pct
        out["cpu_normalized_percent"] = norm_pct
        out["cpu_raw_percent"] = raw_pct
    elif psutil is not None:
        try:
            p_cpu = round(float(psutil.cpu_percent(interval=0.0)), 1)
            out["cpu_percent"] = p_cpu
            out["cpu_normalized_percent"] = p_cpu
            out["cpu_raw_percent"] = p_cpu
        except Exception:
            pass

    # 2. Memory: prefer container cgroup working-set memory & limit (e.g. 443 MB / 4096 MB vs host 177 GB)
    cg_mem = read_cgroup_memory_bytes()
    if cg_mem is not None:
        used_b, limit_b = cg_mem
        out["mem_used_mb"] = int(used_b // (1024 * 1024))
        out["mem_total_mb"] = int(limit_b // (1024 * 1024))
        out["mem_percent"] = round((used_b / max(1, limit_b)) * 100.0, 1)
        out["is_container_quota"] = True
    elif psutil is not None:
        try:
            vm = psutil.virtual_memory()
            out["mem_used_mb"] = int(vm.used // (1024 * 1024))
            out["mem_total_mb"] = int(vm.total // (1024 * 1024))
            out["mem_percent"] = round(float(vm.percent), 1)
        except Exception:
            pass

    if os.name == "nt" and not out["mem_total_mb"]:
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                        ("other", ctypes.c_uint64 * 5)]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            out["mem_total_mb"] = status.total >> 20
            out["mem_used_mb"] = (status.total - status.available) >> 20
            out["mem_percent"] = status.load

    try:
        if hasattr(os, "getloadavg"):
            out["load_avg"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    try:
        du = shutil.disk_usage(str(get_data_dir().parent))
        out["disk_used_gb"] = round(du.used / (1024**3), 2)
        out["disk_total_gb"] = round(du.total / (1024**3), 2)
        out["disk_percent"] = round((du.used / max(1, du.total)) * 100.0, 1)
    except Exception:
        pass

    if psutil is None:
        return out

    try:
        out["boot_uptime_sec"] = max(0, int(now - psutil.boot_time()))
    except Exception:
        pass
    try:
        nio = psutil.net_io_counters()
        if nio is not None:
            out["net_rx_total_mb"] = round(nio.bytes_recv / (1024 * 1024), 1)
            out["net_tx_total_mb"] = round(nio.bytes_sent / (1024 * 1024), 1)
            with _TELEMETRY_LOCK:
                if _LAST_NET is not None:
                    dt = max(0.1, now - _LAST_NET[0])
                    out["net_rx_kbps"] = round(max(0, nio.bytes_recv - _LAST_NET[1]) / 1024.0 / dt, 1)
                    out["net_tx_kbps"] = round(max(0, nio.bytes_sent - _LAST_NET[2]) / 1024.0 / dt, 1)
                _LAST_NET = (now, nio.bytes_recv, nio.bytes_sent)
    except Exception:
        pass
    return out


def local_telemetry(store, *, sample=False, force=False):
    """Collect live readings without writing a row on every dashboard refresh."""
    now = time.time()
    peer = store.peer
    metrics = get_vps_metrics()
    if sample:
        prev = store.latest_vps_metrics()
        if force or prev.get("ts") != int(now//60)*60 or any(
            prev.get(k) != metrics.get(k) for k in store._METRICS
        ):
            store.record_vps_metrics_sample(peer.config.node_id, metrics, now=now)
    return {"node_id": peer.config.node_id, "role": peer.config.role, "captured_at": now,
            "capabilities": ["v2.8.2_layout_purge"],
            "vps": metrics, "services": peer.local_services, "tunnel_state": peer.tunnel_state,
            "is_primary": peer.config.node_id == peer.designated_primary()}


def _proc_running(substr: str) -> bool:
    if psutil is None:
        return False
    target = substr.lower()
    try:
        for p in psutil.process_iter(["name", "cmdline"]):
            name = str(p.info.get("name") or "").lower()
            cmd = " ".join(p.info.get("cmdline") or []).lower()
            if target == "cloudflared" and "127.0.0.1:20242" in cmd:
                continue
            if target in name or target in cmd:
                return True
    except Exception:
        pass
    return False


async def check_services_health(
    client: httpx.AsyncClient,
    *,
    upstream_url: str,
    mihomo_api_url: str,
) -> dict[str, dict[str, Any]]:
    """Probe gateway, aistudio-api, mihomo, and cloudflared health."""
    cf_up = _proc_running("cloudflared")
    services: dict[str, dict[str, Any]] = {
        "gateway": {"online": True, "detail": "运行中"},
        "aistudio_api": {"online": False, "detail": "未连接"},
        "mihomo": {"online": False, "detail": "未运行"},
        "cloudflared": {
            "online": cf_up,
            "detail": "隧道运行中" if cf_up else "未启用公网隧道",
        },
    }
    if not cf_up and _read_text_quiet(get_data_dir() / "pids" / "tunnel.desired") == "standby":
        services["cloudflared"] = {"online": True, "standby": True, "detail": "热备待命（主站失联自动接管）"}
    try:
        r = await client.get(f"{upstream_url.rstrip('/')}/health", timeout=2.5)
        services["aistudio_api"] = {
            "online": r.status_code == 200,
            "detail": f"HTTP {r.status_code}",
        }
    except Exception as exc:
        services["aistudio_api"] = {"online": False, "detail": str(exc)[:100]}

    try:
        r = await client.get(f"{mihomo_api_url.rstrip('/')}/version", timeout=2.0)
        if r.status_code in (200, 401):
            ver = ""
            if r.status_code == 200:
                ver = str((r.json() or {}).get("version") or "")
            services["mihomo"] = {"online": True, "detail": f"FlClash {ver}".strip()}
    except Exception as exc:
        services["mihomo"] = {"online": False, "detail": str(exc)[:100]}

    return services


LOG_COMPONENTS = frozenset({"gateway", "aistudio", "mihomo", "cloudflared", "cloudflared_peer", "watchdog"})


def tail_component_log(component: str, lines: int = 120, *, root: Path | None = None) -> str:
    """Read a bounded tail from one of the managed service logs."""
    if component not in LOG_COMPONENTS:
        raise ValueError("未知的日志组件")
    repo = Path(__file__).resolve().parents[2]
    data = root or get_data_dir()
    candidates = [data / "logs" / f"{component}.log"]
    if data == get_data_dir():
        legacy = {"gateway": repo/"gateway/cache/gateway.log", "aistudio": repo/"aistudio-api/data/aistudio.log",
                  "mihomo": data/"mihomo/mihomo.log", "cloudflared": repo/"cloudflared/quick-gw.log"}
        if component in legacy:
            candidates.append(legacy[component])
    target = next((p for p in candidates if p.is_file() and not p.is_symlink() and not p.parent.is_symlink()), None)
    if target is None:
        return f"暂无 {component} 日志文件（服务可能运行在前台终端或尚未产生日志）。"
    try:
        with target.open("rb") as log:
            log.seek(max(0, target.stat().st_size - 512 * 1024))
            raw = log.read(512 * 1024).decode("utf-8", "replace").splitlines()
        return "\n".join(raw[-max(1, min(int(lines), 500)):])
    except OSError:
        return "读取日志失败"


def restart_systemd_service(component: str) -> tuple[bool, str]:
    """Optionally restart a managed systemd unit on Linux VPS (allowlisted names only)."""
    unit_map = {
        "gateway": "egg-relay-gateway",
        "aistudio": "egg-relay-aistudio",
        "mihomo": "egg-relay-mihomo",
        "cloudflared": "egg-relay-tunnel",
    }
    unit = unit_map.get(component.strip().lower())
    if not unit:
        return False, f"不支持重启未知组件: {component}"
    if platform.system().lower() != "linux" or shutil.which("systemctl") is None:
        return False, "当前环境不是 systemd Linux 主机（若在 Docker 中请使用 docker compose restart）。"
    try:
        proc = subprocess.run(
            ["systemctl", "restart", unit],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0:
            return True, f"已重启服务 {unit}"
        return False, (proc.stderr or proc.stdout or f"exit={proc.returncode}")[:300]
    except Exception as exc:
        return False, str(exc)[:200]
