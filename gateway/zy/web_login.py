"""On-demand remote Google Chrome login session with live CDP screencast & auto HttpOnly cookie capture.

Gives users the exact GGGateway "log into official Google AI Studio directly -> auto-grab cookies"
experience right inside the VPS `/admin` web console:
  - Spawns real Google Chrome on a temporary Xvfb virtual display (routed via local Mihomo proxy).
  - Streams live interactive JPEG frames over WebSocket to an HTML5 <canvas> via CDP `Page.startScreencast`.
  - Forwards clicks, scrolling, typing, and paste events back via CDP `Input.*`.
  - Extracts all HttpOnly Google cookies via CDP `Storage.getCookies`, imports them into `aistudio-api`
    via `/api/accounts/probe-import` (auto-detecting email & Pro/Ultra tier), and shuts down Chrome
    immediately so 0 MB RAM is consumed when idle.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

CDP_PORT = int(os.getenv("ZY_WEBLOGIN_CDP_PORT", "9222"))
DISPLAY_NUM = ":99"
VIEWPORT_W = 1100
VIEWPORT_H = 720
START_URL = "https://aistudio.google.com/"
SESSION_IDLE_TIMEOUT = 600.0  # Auto-close after 10 minutes idle


def find_chrome_binary() -> str | None:
    env_bin = (os.getenv("ZY_CHROME_BIN") or "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
    ):
        found = shutil.which(name)
        if found:
            return found
    return None


def filter_google_cookies(raw_cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter CDP Storage.getCookies output into Cookie-Editor JSON format for aistudio-api."""
    domains = ("google.com", "googleusercontent.com")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in raw_cookies:
        if not isinstance(c, dict):
            continue
        dom = str(c.get("domain") or "").lower()
        if not any(d in dom for d in domains):
            continue
        key = f"{c.get('name')}|{c.get('domain')}|{c.get('path')}"
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "domain": c.get("domain"),
                "expirationDate": c.get("expires"),
                "hostOnly": c.get("hostOnly"),
                "httpOnly": c.get("httpOnly"),
                "name": c.get("name"),
                "path": c.get("path"),
                "sameSite": c.get("sameSite"),
                "secure": c.get("secure"),
                "session": not c.get("expires"),
                "value": c.get("value"),
            }
        )
    return out


def has_aistudio_auth_cookies(cookies: list[dict[str, Any]]) -> bool:
    names = {str(c.get("name") or "") for c in cookies}
    has_psid = bool({"__Secure-1PSID", "__Secure-3PSID", "SID"} & names)
    has_sapisid = bool({"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"} & names)
    return has_psid and has_sapisid


class WebLoginManager:
    """Manages a single on-demand Chrome + Xvfb login session."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._xvfb_proc: subprocess.Popen[bytes] | None = None
        self._chrome_proc: subprocess.Popen[bytes] | None = None
        self._profile_dir: str | None = None
        self._started_at: float = 0.0
        self._last_activity: float = 0.0
        self._watchdog_task: asyncio.Task[None] | None = None

    def is_running(self) -> bool:
        return self._chrome_proc is not None and self._chrome_proc.poll() is None

    def touch(self) -> None:
        self._last_activity = time.time()

    def status(self) -> dict[str, Any]:
        chrome_bin = find_chrome_binary()
        return {
            "supported": bool(chrome_bin),
            "chrome_bin": chrome_bin or "",
            "xvfb_available": bool(shutil.which("Xvfb")),
            "running": self.is_running(),
            "started_at": self._started_at,
            "viewport": {"width": VIEWPORT_W, "height": VIEWPORT_H},
        }

    async def start(self, *, use_proxy: bool = True, proxy_url: str = "http://127.0.0.1:7890") -> dict[str, Any]:
        async with self._lock:
            if self.is_running():
                self.touch()
                return await self._get_target_info()

            chrome_bin = find_chrome_binary()
            if not chrome_bin:
                raise RuntimeError("服务器未安装 Google Chrome / Chromium，无法启动网页直登。")

            await self._cleanup_locked()

            env = dict(os.environ)
            use_xvfb = bool(shutil.which("Xvfb")) and os.name == "posix"
            if use_xvfb:
                self._xvfb_proc = subprocess.Popen(
                    ["Xvfb", DISPLAY_NUM, "-screen", "0", f"{VIEWPORT_W}x{VIEWPORT_H}x24", "-nolisten", "tcp"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                env["DISPLAY"] = DISPLAY_NUM
                await asyncio.sleep(0.5)

            self._profile_dir = tempfile.mkdtemp(prefix="zy_chrome_login_")
            args = [
                chrome_bin,
                f"--remote-debugging-port={CDP_PORT}",
                "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={self._profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-blink-features=AutomationControlled",
                "--disable-infobars",
                "--lang=zh-CN",
                f"--window-size={VIEWPORT_W},{VIEWPORT_H}",
                "--window-position=0,0",
            ]
            if not use_xvfb:
                args.append("--headless=new")
            if use_proxy and proxy_url:
                args.append(f"--proxy-server={proxy_url}")
            args.append(START_URL)

            self._chrome_proc = subprocess.Popen(
                args,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._started_at = time.time()
            self._last_activity = self._started_at

            # Wait for CDP port to become ready
            info = None
            for _ in range(30):
                await asyncio.sleep(0.4)
                if self._chrome_proc.poll() is not None:
                    raise RuntimeError("Chrome 进程意外退出，请检查服务器内存或依赖。")
                try:
                    info = await self._get_target_info()
                    if info.get("page_ws"):
                        break
                except Exception:
                    pass
            if not info or not info.get("page_ws"):
                await self._cleanup_locked()
                raise RuntimeError("等待 Chrome CDP 调试端口超时。")

            if self._watchdog_task is None or self._watchdog_task.done():
                self._watchdog_task = asyncio.create_task(self._watchdog_loop())
            return info

    async def _watchdog_loop(self) -> None:
        while True:
            await asyncio.sleep(15.0)
            if not self.is_running():
                return
            if time.time() - self._last_activity > SESSION_IDLE_TIMEOUT:
                await self.stop()
                return

    async def _get_target_info(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=3.0) as c:
            ver = (await c.get(f"http://127.0.0.1:{CDP_PORT}/json/version")).json()
            pages = (await c.get(f"http://127.0.0.1:{CDP_PORT}/json/list")).json()
        page_ws = ""
        page_url = ""
        for p in pages:
            if isinstance(p, dict) and p.get("type") == "page" and p.get("webSocketDebuggerUrl"):
                page_ws = str(p["webSocketDebuggerUrl"])
                page_url = str(p.get("url") or "")
                break
        return {
            "browser": ver.get("Browser", ""),
            "browser_ws": ver.get("webSocketDebuggerUrl", ""),
            "page_ws": page_ws,
            "page_url": page_url,
            "viewport": {"width": VIEWPORT_W, "height": VIEWPORT_H},
        }

    async def grab_google_cookies(self) -> tuple[list[dict[str, Any]], str]:
        """Extract all HttpOnly Google cookies from the active Chrome session via CDP."""
        import websockets

        info = await self._get_target_info()
        ws_url = info.get("browser_ws") or info.get("page_ws")
        if not ws_url:
            raise RuntimeError("登录浏览器尚未就绪")
        async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Storage.getCookies", "params": {}}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == 1:
                    raw = (msg.get("result") or {}).get("cookies") or []
                    return filter_google_cookies(raw), str(info.get("page_url") or "")

    async def stop(self) -> None:
        async with self._lock:
            await self._cleanup_locked()

    async def _cleanup_locked(self) -> None:
        for proc in (self._chrome_proc, self._xvfb_proc):
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        self._chrome_proc = None
        self._xvfb_proc = None
        if self._profile_dir:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None


web_login_manager = WebLoginManager()
