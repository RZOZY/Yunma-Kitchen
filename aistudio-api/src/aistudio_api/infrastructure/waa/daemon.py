"""Local waa-signer subprocess manager using multiplexed stdio NDJSON IPC.

Lifecycle guarantees:
1. Parent-child pipe binding: when Python exits or crashes, the OS closes the
   child's stdin write end, causing Go's stdin reader to hit EOF and exit.
2. Linux kernel PR_SET_PDEATHSIG (SIGTERM) on fork/exec as an extra safeguard.
3. Explicit graceful shutdown (`shutdown` RPC + stdin EOF + wait/terminate/kill)
   and synchronous atexit fallback.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import ctypes
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from aistudio_api.domain.errors import TransportError
from aistudio_api.infrastructure.utils.logger import get_logger

logger = get_logger("waa.daemon")

_PR_SET_PDEATHSIG = 1
_MAX_IPC_LINE_BYTES = 64 * 1024 * 1024


def _repo_root() -> Path:
    """Repository root directory (4 levels above this module)."""
    return Path(__file__).resolve().parents[4]


def signer_binary_path(root_dir: Path | None = None) -> Path:
    """Return expected path to the compiled local waa-signer binary."""
    if root_dir is None:
        override = (os.getenv("AISTUDIO_WAA_SIGNER_BIN") or "").strip()
        if override:
            return Path(override)
    bin_name = "waa-signer.exe" if sys.platform == "win32" else "waa-signer"
    return (root_dir or _repo_root()) / "waa-signer" / "bin" / bin_name


def is_signer_binary_ready(root_dir: Path | None = None) -> bool:
    """Check whether the local waa-signer binary exists and is executable."""
    bin_path = signer_binary_path(root_dir)
    return bin_path.is_file() and (
        sys.platform == "win32" or os.access(bin_path, os.X_OK)
    )


def _missing_binary_message(bin_path: Path) -> str:
    install_cmd = ".\\install.bat" if sys.platform == "win32" else "bash install.sh"
    return (
        f"未检测到本地 WAA 签名器二进制文件: {bin_path}。"
        f"请先运行一键安装编译脚本: {install_cmd}"
    )


def _accept_language_for_locale(locale_tag: str) -> str:
    clean = (locale_tag or "en-US").strip()
    low = clean.lower()
    if low.startswith("zh-tw") or low.startswith("zh-hant"):
        return "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7"
    if low.startswith("zh-hk"):
        return "zh-HK,zh-TW;q=0.9,en-US;q=0.8,en;q=0.7"
    if low.startswith("zh"):
        return "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"
    if low.startswith("ja"):
        return "ja-JP,ja;q=0.9,en-US;q=0.8,en;q=0.7"
    if low.startswith("ko"):
        return "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7"
    if low.startswith("en-sg"):
        return "en-SG,en-US;q=0.9,en;q=0.8"
    return f"{clean},en;q=0.9" if not low.startswith("en-us") else "en-US,en;q=0.9"


def _geo_from_region_hint(hint: str) -> tuple[str, str] | None:
    text = (hint or "").strip()
    if not text:
        return None
    up = text.upper()
    if any(k in up for k in ("TW", "TAIWAN", "TAIPEI")) or any(k in text for k in ("台湾", "台北", "台中", "新北")):
        return ("Asia/Taipei", "zh-TW")
    if any(k in up for k in ("HK", "HONG KONG", "HONGKONG")) or "香港" in text:
        return ("Asia/Hong_Kong", "zh-HK")
    if any(k in up for k in ("JP", "JAPAN", "TOKYO", "OSAKA")) or any(k in text for k in ("日本", "东京", "大阪")):
        return ("Asia/Tokyo", "ja-JP")
    if any(k in up for k in ("SG", "SINGAPORE", "SGP")) or any(k in text for k in ("新加坡", "狮城")):
        return ("Asia/Singapore", "en-SG")
    if any(k in up for k in ("KR", "KOREA", "SEOUL")) or any(k in text for k in ("韩国", "首尔")):
        return ("Asia/Seoul", "ko-KR")
    if any(k in up for k in ("US", "USA", "LAX", "SJC", "SEA")) or "美国" in text:
        return ("America/Los_Angeles", "en-US")
    return None


def resolve_proxy_geo_profile() -> tuple[str, str, str]:
    """Resolve consistent (timezone_iana, locale_tag, accept_language) aligned with the active proxy exit region."""
    env_tz = os.getenv("AISTUDIO_TIMEZONE", "").strip()
    env_loc = (os.getenv("AISTUDIO_LOCALE") or os.getenv("WAA_LOCALE") or "").strip()
    if env_tz and env_loc:
        return env_tz, env_loc, _accept_language_for_locale(env_loc)

    cfg_tz = ""
    cfg_loc = ""
    with contextlib.suppress(Exception):
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_configured_rotator_settings,
        )

        rot = get_configured_rotator_settings()
        cfg_tz = str(rot.get("proxy_timezone") or "").strip()
        cfg_loc = str(rot.get("proxy_locale") or "").strip()

    hint_geo: tuple[str, str] | None = None
    with contextlib.suppress(Exception):
        from aistudio_api.config import resolve_data_dir

        data_parent = resolve_data_dir().resolve().parent
        prof_path = data_parent / "mihomo" / "profiles.json"
        if prof_path.is_file():
            pdata = json.loads(prof_path.read_text(encoding="utf-8"))
            active_id = str(pdata.get("active_profile_id") or "")
            for prof in pdata.get("profiles") or []:
                if isinstance(prof, dict) and (not active_id or prof.get("id") == active_id):
                    sel = prof.get("selected_map") or {}
                    if isinstance(sel, dict):
                        for grp_key in ("Google", "Gemini", "AI 策略总组", "Proxy", "Auto TW", "GLOBAL"):
                            if grp_key in sel and sel[grp_key]:
                                hint_geo = _geo_from_region_hint(str(sel[grp_key]))
                                if hint_geo:
                                    break
                        if not hint_geo:
                            for val in sel.values():
                                hint_geo = _geo_from_region_hint(str(val))
                                if hint_geo:
                                    break
                    break

    if not hint_geo:
        sys_tz = os.getenv("TZ", "").strip()
        if sys_tz in ("Asia/Taipei", "Asia/Shanghai"):
            hint_geo = ("Asia/Taipei", "zh-TW")

    default_tz, default_loc = hint_geo or ("America/Los_Angeles", "en-US")
    final_tz = env_tz or cfg_tz or default_tz
    final_loc = env_loc or cfg_loc or default_loc
    return final_tz, final_loc, _accept_language_for_locale(final_loc)


def _set_parent_death_signal() -> None:
    """Linux kernel-level hook: child process receives SIGTERM if parent dies."""
    if sys.platform != "linux":
        return
    try:
        libc = ctypes.CDLL(None)
        libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)
    except Exception:
        pass


class LocalSignerProcess:
    """Manages a single local waa-signer child process over multiplexed stdio NDJSON."""

    def __init__(self, binary_path: Path | None = None) -> None:
        self._binary_path = binary_path
        self._proc: asyncio.subprocess.Process | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._start_lock: asyncio.Lock | None = None
        self._write_lock: asyncio.Lock | None = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, object]]] = {}
        self._ready_future: asyncio.Future[dict[str, object]] | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None

    def _resolve_binary(self) -> Path:
        return self._binary_path or signer_binary_path()

    def _ensure_loop_primitives(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._start_lock = asyncio.Lock()
            self._write_lock = asyncio.Lock()
        return loop

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def geo_matches_current(self) -> bool:
        active_geo = getattr(self, "_active_geo", None)
        if active_geo is None:
            return True
        tz_now, loc_now, _ = resolve_proxy_geo_profile()
        return active_geo == (tz_now, loc_now)

    def _build_command(self, bin_path: Path) -> list[str]:
        from aistudio_api.config import resolve_data_dir, settings

        with contextlib.suppress(Exception):
            prune_orphan_waa_workers()
        state_dir = resolve_data_dir() / "waa_workers"
        state_dir.mkdir(parents=True, exist_ok=True)
        from aistudio_api.infrastructure.gateway.model_defaults import (
            get_pool_capacity_settings,
        )

        cmd = [str(bin_path), "-state-dir", str(state_dir),
               "-max-workers", str(get_pool_capacity_settings()["max_workers"])]

        proxy = (
            settings.proxy_url
            or os.getenv("AISTUDIO_PROXY")
            or os.getenv("HTTPS_PROXY")
            or os.getenv("https_proxy")
            or ""
        ).strip()
        if proxy:
            cmd.extend(["-proxy", proxy])
        tz_val, loc_val, _ = resolve_proxy_geo_profile()
        self._active_geo: tuple[str, str] = (tz_val, loc_val)
        if tz_val:
            cmd.extend(["-timezone", tz_val])
        if loc_val:
            cmd.extend(["-locale", loc_val])
        return cmd

    async def ensure_started(self) -> None:
        """Start the local waa-signer IPC child process if not already running."""
        loop = self._ensure_loop_primitives()
        assert self._start_lock is not None
        async with self._start_lock:
            if self.is_running:
                if self.geo_matches_current:
                    return
                logger.info(
                    "代理地区变更 (%s -> %s)，热重启 WAA 签名进程对齐时区与语言指纹",
                    getattr(self, "_active_geo", None),
                    resolve_proxy_geo_profile()[:2],
                )
                await self.stop()

            bin_path = self._resolve_binary()
            if not (
                bin_path.is_file()
                and (sys.platform == "win32" or os.access(bin_path, os.X_OK))
            ):
                raise TransportError(_missing_binary_message(bin_path))

            cmd = self._build_command(bin_path)
            popen_kwargs: dict[str, object] = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "cwd": str(bin_path.parent.parent),
                "limit": _MAX_IPC_LINE_BYTES,
            }
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = (
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                )
            else:
                popen_kwargs["preexec_fn"] = _set_parent_death_signal

            logger.info("启动本地 WAA IPC 签名进程: %s", bin_path)
            self._ready_future = loop.create_future()
            self._pending.clear()
            self._proc = await asyncio.create_subprocess_exec(*cmd, **popen_kwargs)  # type: ignore[arg-type]
            self._stdout_task = asyncio.create_task(self._read_stdout_loop())
            self._stderr_task = asyncio.create_task(self._read_stderr_loop())

            try:
                ready = await asyncio.wait_for(self._ready_future, timeout=10.0)
                logger.info(
                    "本地 WAA IPC 签名进程已就绪 (PID=%d, engine=%s)",
                    self._proc.pid,
                    ready.get("engine", "spidermonkey-152"),
                )
            except Exception as exc:
                await self.stop()
                raise TransportError(f"本地 WAA 签名进程启动失败: {exc}") from exc

    async def _read_stdout_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        close_reason = "waa-signer IPC stdout closed"
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError as exc:
                    logger.warning(
                        "忽略非法的 waa-signer IPC 响应: %s (%s)", text[:200], exc
                    )
                    continue
                if not isinstance(msg, dict):
                    continue

                if msg.get("event") == "ready":
                    if self._ready_future is not None and not self._ready_future.done():
                        self._ready_future.set_result(msg)
                    continue

                raw_id = msg.get("id")
                if isinstance(raw_id, int):
                    fut = self._pending.pop(raw_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
        except asyncio.CancelledError:
            close_reason = "waa-signer IPC reader cancelled"
            raise
        except Exception as exc:
            close_reason = f"waa-signer IPC stdout error: {exc}"
            logger.warning("读取 waa-signer IPC 输出异常: %s", exc)
        finally:
            if self._ready_future is not None and not self._ready_future.done():
                self._ready_future.set_exception(TransportError(close_reason))
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(TransportError(close_reason))
            self._pending.clear()

    async def _read_stderr_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if not text:
                    continue
                if "level=ERROR" in text:
                    logger.error("[waa-signer] %s", text)
                elif "level=WARN" in text:
                    logger.warning("[waa-signer] %s", text)
                else:
                    logger.debug("[waa-signer] %s", text)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def request(
        self,
        method: str,
        params: dict[str, object] | None = None,
        *,
        timeout: float = 95.0,
        manage_lifecycle: bool = True,
    ) -> dict[str, object]:
        """Send one IPC request over stdin and await its correlated response."""
        if manage_lifecycle:
            await self.ensure_started()
        loop = asyncio.get_running_loop()
        if loop is not self._loop or self._write_lock is None:
            raise TransportError("WAA IPC is unavailable on this event loop")
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise TransportError("本地 WAA 签名进程不可用")

        self._next_id += 1
        req_id = self._next_id
        fut: asyncio.Future[dict[str, object]] = loop.create_future()
        self._pending[req_id] = fut

        payload: dict[str, object] = {"id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        encoded = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")

        try:
            async with self._write_lock:
                proc.stdin.write(encoded)
                await proc.stdin.drain()
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.CancelledError:
            self._pending.pop(req_id, None)
            raise
        except TimeoutError as exc:
            self._pending.pop(req_id, None)
            raise TransportError(f"waa-signer IPC 请求超时 ({method})") from exc
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            self._pending.pop(req_id, None)
            if manage_lifecycle:
                await self.stop()
            raise TransportError(f"waa-signer IPC 管道中断: {exc}") from exc
        except Exception:
            self._pending.pop(req_id, None)
            raise

    async def health(self, *, timeout: float = 5.0) -> dict[str, object]:
        """Query local IPC signer health and active worker count."""
        return await self.request("health", timeout=timeout)

    async def stop(self) -> None:
        """Gracefully shut down the local waa-signer child process."""
        proc = self._proc
        self._proc = None

        if proc is not None and proc.returncode is None:
            pid = proc.pid
            logger.info("停止本地 WAA IPC 签名进程 (PID %d)", pid)
            if proc.stdin is not None:
                with contextlib.suppress(Exception):
                    self._next_id += 1
                    shutdown_msg = (
                        json.dumps({"id": self._next_id, "method": "shutdown"}) + "\n"
                    ).encode("utf-8")
                    proc.stdin.write(shutdown_msg)
                    await proc.stdin.drain()
                with contextlib.suppress(Exception):
                    proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                with contextlib.suppress(Exception):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except TimeoutError:
                    with contextlib.suppress(Exception):
                        proc.kill()
                        await proc.wait()

        for task in (self._stdout_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
        self._stdout_task = None
        self._stderr_task = None
        self._ready_future = None
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    def stop_sync(self) -> None:
        """Best-effort synchronous cleanup for interpreter exit (atexit)."""
        proc = self._proc
        self._proc = None
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(Exception):
            if proc.stdin is not None:
                proc.stdin.close()
        with contextlib.suppress(Exception):
            proc.terminate()


def account_worker_key(cookies: dict[str, str], auth_user: str) -> str:
    seed = cookies.get("SAPISID") or cookies.get("__Secure-3PAPISID") or cookies.get("SID")
    if not seed:
        seed = json.dumps(cookies, sort_keys=True)
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    user = str(auth_user).strip()
    return f"acc_{digest}_u{int(user) if user.isdigit() else 0}"


@dataclass
class _Slot:
    process: LocalSignerProcess = field(default_factory=lambda: LocalSignerProcess())
    in_flight: int = 0
    last_used: float = field(default_factory=time.monotonic)
    warm: bool = False


class SignerProcessPool:
    """Shared single-process Go WAA WorkerPool wrapper with startup-concurrency gating.

    Go's ``waa-signer`` already maintains an isolated per-account ``WorkerPool`` in ~95 MB RSS total
    for 8+ accounts, avoiding multi-process LRU cold-start thrashing under round-robin scheduling.
    """

    def __init__(self, resident_workers: int, max_workers: int, startup_concurrency: int):
        self.slots: dict[str, _Slot] = {}
        self._shared: LocalSignerProcess = LocalSignerProcess()
        self._warm_keys: set[str] = set()
        self._key_in_flight: dict[str, int] = {}
        self.resident_workers = resident_workers
        self.max_workers = max_workers
        self.startup_concurrency = max(1, startup_concurrency)
        self._condition = asyncio.Condition()
        self._starting = 0
        self._closed = False

    @property
    def is_running(self) -> bool:
        return self._shared.is_running

    async def ensure_started(self) -> None:
        async with self._condition:
            if not self._shared.is_running or not self._shared.geo_matches_current:
                self._warm_keys.clear()
                await self._shared.ensure_started()

    async def resize(self, resident_workers: int, max_workers: int, startup_concurrency: int) -> None:
        async with self._condition:
            self.resident_workers = resident_workers
            self.max_workers = max_workers
            self.startup_concurrency = max(1, startup_concurrency)
            self._condition.notify_all()

        if self._shared.is_running:
            with contextlib.suppress(Exception):
                await self._shared.request("pool.resize", {"maxWorkers": max_workers}, timeout=5.0)

    async def _reserve(self, key: str, *, force_cold: bool = False) -> bool:
        async with self._condition:
            while not self._closed:
                if self._shared.is_running and not self._shared.geo_matches_current:
                    if sum(self._key_in_flight.values()) > 0:
                        await self._condition.wait()
                        continue
                    self._warm_keys.clear()
                    await self._shared.stop()
                if force_cold:
                    self._warm_keys.discard(key)
                is_warm = (not force_cold) and key in self._warm_keys and self._shared.is_running
                if is_warm:
                    self._key_in_flight[key] = self._key_in_flight.get(key, 0) + 1
                    return False
                if self._starting >= self.startup_concurrency or self._key_in_flight.get(key, 0) > 0:
                    await self._condition.wait()
                    continue
                self._key_in_flight[key] = self._key_in_flight.get(key, 0) + 1
                self._starting += 1
                return True
            raise TransportError("Signer pool is closed")

    async def request(
        self, method: str, params: dict[str, object], *, account_key: str, timeout: float = 95.0,
    ) -> dict[str, object]:
        cold = await self._reserve(account_key, force_cold=bool(params.get("forceRecreate")))
        try:
            result = await self._shared.request(method, params, timeout=timeout)
            if bool(result.get("ok")):
                self._warm_keys.add(account_key)
            else:
                self._warm_keys.discard(account_key)
            return result
        finally:
            async with self._condition:
                if cold:
                    self._starting -= 1
                rem = self._key_in_flight.get(account_key, 1) - 1
                if rem <= 0:
                    self._key_in_flight.pop(account_key, None)
                else:
                    self._key_in_flight[account_key] = rem
                self._condition.notify_all()

    async def stop(self) -> None:
        self._closed = True
        async with self._condition:
            self._warm_keys.clear()
            self._key_in_flight.clear()
            self._condition.notify_all()
            await self._shared.stop()

    def stop_sync(self) -> None:
        self._warm_keys.clear()
        self._shared.stop_sync()


_signer_process: SignerProcessPool | None = None


def get_signer_process() -> SignerProcessPool:
    global _signer_process
    if _signer_process is None:
        from aistudio_api.infrastructure.gateway.model_defaults import get_pool_capacity_settings

        cfg = get_pool_capacity_settings()
        _signer_process = SignerProcessPool(
            int(cfg["resident_workers"]), int(cfg["max_workers"]), int(cfg["startup_concurrency"])
        )
    return _signer_process


def get_active_worker_count() -> int:
    if _signer_process is None or not _signer_process.is_running:
        return 0
    return max(1, len(_signer_process._warm_keys))


async def apply_worker_pool_limits(resident_workers: int, max_workers: int, startup_concurrency: int) -> None:
    await get_signer_process().resize(resident_workers, max_workers, startup_concurrency)


def mock_upstream_signer_disabled() -> bool:
    return os.getenv("AISTUDIO_DISABLE_WAA_SIGNER_FOR_MOCK_UPSTREAM", "").strip().lower() in {
        "1", "true", "yes", "on",
    }


async def probe_waa_signer(*, timeout: float = 0.25) -> dict[str, str]:
    """Check the existing IPC channel without creating, restarting or stopping the signer."""
    if mock_upstream_signer_disabled():
        return {"status": "mock_disabled", "detail": "Signer disabled for mock upstream"}
    try:
        # Bound the filesystem check, lock acquisition, pipe drain and correlated reply.
        async with asyncio.timeout(timeout):
            try:
                ready = await asyncio.to_thread(is_signer_binary_ready)
            except OSError:
                ready = False
            if not ready:
                return {"status": "binary_missing", "detail": "Signer executable unavailable"}
            pool = _signer_process
            if pool is None or not pool.is_running:
                return {"status": "daemon_down", "detail": "Signer process is not running"}
            reply = await pool._shared.request("health", timeout=timeout, manage_lifecycle=False)
        if reply.get("ok") is True:
            return {"status": "ipc_healthy", "detail": "Signer IPC health check passed"}
    except TimeoutError:
        return {"status": "daemon_down", "detail": "Signer IPC health check timed out"}
    except (TransportError, OSError, RuntimeError, ValueError):
        return {"status": "daemon_down", "detail": "Signer IPC unavailable"}
    return {"status": "daemon_down", "detail": "Signer rejected IPC health check"}


async def ensure_signer_ready() -> None:
    """Verify binary and start local waa-signer IPC process on service startup."""
    if mock_upstream_signer_disabled():
        logger.info("Mock upstream enabled, skipping WAA signer startup")
        return
    bin_path = signer_binary_path()
    if not is_signer_binary_ready():
        logger.error("%s", _missing_binary_message(bin_path))
        return
    try:
        await get_signer_process().ensure_started()
    except Exception as exc:
        logger.warning("预启动本地 WAA IPC 签名进程失败（将在首次请求时重试）: %s", exc)


async def stop_signer_daemon() -> None:
    """Stop the shared local waa-signer IPC process cleanly."""
    global _signer_process
    if _signer_process is not None:
        await _signer_process.stop()
        _signer_process = None


def prune_orphan_waa_workers(*, allow_empty: bool = False) -> int:
    """清理 data/aistudio/waa_workers 下已无对应在册账号的旧代际孤儿缓存目录，释放磁盘与句柄。"""
    from aistudio_api.config import resolve_data_dir
    from aistudio_api.infrastructure.account.account_store import AccountStore
    from aistudio_api.infrastructure.account.cookie_parser import (
        load_cookies_from_auth_file,
    )

    state_dir = resolve_data_dir() / "waa_workers"
    if not state_dir.is_dir():
        return 0
    store = AccountStore()
    accounts = store.list_accounts()
    if not accounts and not allow_empty:
        return 0

    active_keys: set[str] = set()
    for acc in accounts:
        auth_path = store.get_auth_path(acc.id)
        if not auth_path or not auth_path.is_file():
            continue
        cookies = load_cookies_from_auth_file(auth_path)
        seed = (
            cookies.get("SAPISID")
            or cookies.get("__Secure-3PAPISID")
            or cookies.get("SID")
            or ""
        )
        if not seed:
            continue
        active_keys.add(account_worker_key(cookies, str(acc.auth_user or "0")))

    if not active_keys and not allow_empty:
        return 0

    removed = 0
    for child in list(state_dir.iterdir()):
        if not child.is_dir() or not child.name.startswith("acc_"):
            continue
        if child.name not in active_keys:
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    if removed:
        logger.info("已清理过期孤儿 WAA Worker 目录: %d 个", removed)
    return removed


def _atexit_cleanup() -> None:
    if _signer_process is not None:
        _signer_process.stop_sync()


atexit.register(_atexit_cleanup)
