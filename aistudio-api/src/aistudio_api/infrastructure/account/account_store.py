"""账号存储层，管理多 Google 账号的注册表与 Cookie 凭据。"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from os.path import basename, join, realpath
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import ClassVar

from aistudio_api.infrastructure.utils.common import atomic_write_json
from aistudio_api.infrastructure.utils.logger import get_logger

from .account_records import (
    AccountMeta,
    AccountPreset,
    Registry,
    merge_meta_tier,
    resolved_tier,
    same_generation,
)
from .benefit import BENEFIT_TIER_TO_NAME
from .cookie_parser import normalize_benefit_tier

logger = get_logger("account_store")


def is_primary_write_allowed() -> bool:
    """V3.1 is standalone. The local process always owns account and quota writes."""
    return True


def _atomic_write_json(path: Path, data: object) -> None:
    atomic_write_json(path, data, compact=True, mode=0o600)


def _snapshot_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _restore_file(path: Path, original: bytes | None) -> None:
    if original is None:
        path.unlink(missing_ok=True)
        return
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp:
            temp.write(original)
        Path(temp.name).replace(path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


# 默认搜索路径（与 config.py 保持一致）
_SEARCH_ROOTS: list[Path] = [
    Path.cwd(),
    Path(__file__)
    .resolve()
    .parents[4],  # src/aistudio_api/infrastructure/account -> 项目根
]


def _safe_account_dir(accounts_dir: Path, account_id: str) -> Path:
    """验证并返回安全的账号子目录路径，防止路径遍历攻击。"""
    raw = str(account_id or "").strip()
    clean_id = "".join(c for c in raw if c.isalnum() or c in ("-", "_", ".", "@"))
    safe_name = basename(clean_id)
    if (
        not safe_name
        or safe_name != account_id
        or safe_name in (".", "..")
        or ".." in safe_name
    ):
        raise ValueError(f"Invalid or unsafe account_id: {account_id!r}")
    base_str = realpath(str(accounts_dir))
    target_str = realpath(join(base_str, safe_name))
    prefix = base_str if base_str.endswith(os.sep) else base_str + os.sep
    if not target_str.startswith(prefix):
        raise ValueError(f"Account path escapes base directory: {account_id!r}")
    return Path(target_str)


def _resolve_accounts_dir() -> Path:
    """发现 accounts 目录，默认为 data/accounts。"""
    env = os.getenv("AISTUDIO_ACCOUNTS_DIR")
    if env:
        return Path(env).resolve()
    for root in _SEARCH_ROOTS:
        candidate = root / "data" / "accounts"
        if candidate.is_dir():
            return candidate
    # 默认在第一个搜索根下创建
    return (_SEARCH_ROOTS[0] / "data" / "accounts").resolve()


def _generate_account_id() -> str:
    """生成 acc_ 前缀的随机 ID。"""
    import secrets

    return f"acc_{secrets.token_hex(4)}"


def _load_system_presets_from_config() -> list[AccountPreset]:
    """从 config.yaml 读取系统预设方案。"""
    from aistudio_api.infrastructure.gateway.model_defaults import (
        get_configured_presets,
    )

    raw_list = get_configured_presets()
    if not raw_list:
        return []
    now = datetime.now(UTC).isoformat()
    presets = []
    for item in raw_list:
        p = AccountPreset.from_dict(item)
        p.is_system = True
        p.created_at = p.created_at or now
        p.updated_at = now
        presets.append(p)
    return presets


class AccountStore:
    """账号存储管理器（线程安全单例，支持原子文件替换）。"""

    _instances: ClassVar[dict[Path, AccountStore]] = {}
    _singleton_lock = threading.Lock()
    _initialized: bool = False

    def __new__(cls, accounts_dir: Path | None = None) -> AccountStore:
        resolved_dir = (accounts_dir or _resolve_accounts_dir()).resolve()
        with cls._singleton_lock:
            if resolved_dir not in cls._instances:
                instance = super().__new__(cls)
                cls._instances[resolved_dir] = instance
            return cls._instances[resolved_dir]

    def __init__(self, accounts_dir: Path | None = None) -> None:
        if getattr(self, "_initialized", False):
            return
        self._accounts_dir = (accounts_dir or _resolve_accounts_dir()).resolve()
        self._registry_path = self._accounts_dir / "registry.json"
        self._presets_path = self._accounts_dir / "presets.json"
        self._registry: Registry | None = None
        self._presets: dict[str, AccountPreset] | None = None
        self._lock = threading.Lock()
        self._cookie_locks: dict[Path, threading.Lock] = {}
        self._runtime_active_id: str | None = None
        self._accounts_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_default_presets()
        self._initialized = True

    def _load_registry(self) -> Registry:
        """加载注册表（线程安全）。"""
        with self._lock:
            return self._load_registry_locked()

    def _load_registry_locked(self) -> Registry:
        if self._registry is not None:
            return self._registry
        if not self._registry_path.exists():
            self._registry = Registry(accounts={})
            return self._registry
        try:
            data = json.loads(self._registry_path.read_text(encoding="utf-8"))
            self._registry = Registry.from_dict(data)
        except Exception:
            self._registry = Registry(accounts={})
            return self._registry
        try:
            reconciled = False
            for acc_id, acc in self._registry.accounts.items():
                try:
                    meta_path = _safe_account_dir(self._accounts_dir, acc_id) / "meta.json"
                    mdata = json.loads(meta_path.read_text(encoding="utf-8"))
                    if not isinstance(mdata, dict):
                        continue
                    if not acc.email and mdata.get("email"):
                        acc.email = str(mdata["email"])
                        reconciled = True
                    if merge_meta_tier(acc, mdata):
                        reconciled = True
                    elif (
                        acc.tier_checked_at is not None and same_generation(acc, mdata)
                        and (mdata.get("tier"), mdata.get("tier_checked_at")) != (acc.tier, acc.tier_checked_at)
                    ):
                        # Request headers read meta.json directly, even after a restart.
                        mdata.update(tier=acc.tier, tier_checked_at=acc.tier_checked_at)
                        _atomic_write_json(meta_path, mdata)
                except FileNotFoundError:
                    continue
                except (OSError, TypeError, ValueError):
                    logger.warning("Could not reconcile startup metadata for account=%s", acc_id, exc_info=True)
            if self._sync_sibling_cookies_locked(self._registry) or reconciled:
                _atomic_write_json(self._registry_path, self._registry.to_dict())
        except Exception:
            logger.warning("Account startup repair failed, keeping loaded registry", exc_info=True)
        return self._registry

    def reload_from_disk(self) -> dict[str, object]:
        """刷新本地注册表与预设，文件未到齐时保留已有记录。"""
        with self._lock:
            current = self._registry or Registry(accounts={})
            try:
                data = json.loads(self._registry_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
                    raise ValueError("Invalid registry")
                candidate = Registry.from_dict(data)
                if len(candidate.accounts) != len(data["accounts"]):
                    raise ValueError("Invalid account entry")
                for aid, acc in list(candidate.accounts.items()):
                    if acc.id != aid:
                        raise ValueError("Account ID mismatch")
                    directory = _safe_account_dir(self._accounts_dir, aid)
                    if not (directory / "auth.json").is_file():
                        if aid in current.accounts:
                            candidate.accounts[aid] = current.accounts[aid]
                        else:
                            del candidate.accounts[aid]
                        continue
                    try:
                        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
                        if not isinstance(meta, dict):
                            continue
                        if not acc.email and meta.get("email"):
                            acc.email = str(meta["email"])
                        meta_rot = float(meta.get("last_rotated_at") or 0)
                        if meta_rot > float(acc.last_rotated_at or 0):
                            acc.last_rotated_at = meta_rot
                            if meta.get("cookie_id"):
                                acc.cookie_id = str(meta["cookie_id"])
                        elif not acc.cookie_id and meta.get("cookie_id"):
                            acc.cookie_id = str(meta["cookie_id"])
                        merge_meta_tier(acc, meta)
                    except (OSError, ValueError, TypeError):
                        continue
                if candidate.active_account_id not in candidate.accounts:
                    candidate.active_account_id = None
                current = candidate
            except (OSError, ValueError, TypeError):
                pass
            self._registry = current

            if self._presets_path.is_file():
                with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
                    self._presets = self._read_presets(_load_system_presets_from_config())
            return {
                "ok": True,
                "account_count": len(current.accounts),
                "active_account_id": current.active_account_id,
            }

    def _write_existing_meta(self, acc: AccountMeta) -> None:
        meta_path = _safe_account_dir(self._accounts_dir, acc.id) / "meta.json"
        if meta_path.exists():
            _atomic_write_json(meta_path, acc.to_dict())

    def list_accounts(self) -> list[AccountMeta]:
        """列出所有账号。"""
        with self._lock:
            return list(self._load_registry_locked().accounts.values())

    def _find_registered_account(
        self, registry: Registry, account_id: str
    ) -> AccountMeta | None:
        return registry.accounts.get(account_id)

    def get_account(self, account_id: str) -> AccountMeta | None:
        """获取单个账号。"""
        registry = self._load_registry()
        return self._find_registered_account(registry, account_id)

    def is_cookie_generation_current(
        self, account_id: str, cookie_id: str | None
    ) -> bool:
        """校验请求捕获的导入代际，防止旧异步结果写回新凭据。"""
        account = self.get_account(account_id)
        return account is not None and (account.cookie_id or "") == (cookie_id or "")

    def get_active_account(self) -> AccountMeta | None:
        """获取当前活跃账号，若未设置或已被禁用则回退到首个可用账号。"""
        registry = self._load_registry()
        if self._runtime_active_id:
            active = registry.accounts.get(self._runtime_active_id)
            if active and active.enabled:
                return active
            self._runtime_active_id = None
        if (
            registry.active_account_id
            and registry.active_account_id in registry.accounts
        ):
            active = registry.accounts[registry.active_account_id]
            if active.enabled:
                return active
        if registry.accounts:
            first_enabled = next(
                (acc for acc in registry.accounts.values() if acc.enabled),
                None,
            )
            if first_enabled is not None:
                self._runtime_active_id = first_enabled.id
                return first_enabled
        return None

    def get_active_auth_path(self) -> Path | None:
        """获取当前活跃账号的 auth.json 路径。"""
        account = self.get_active_account()
        if account is None:
            return None
        return self._accounts_dir / account.id / "auth.json"

    def set_active_account(self, account_id: str, *, persist: bool = True) -> AccountMeta | None:
        """设置活跃账号，返回账号元数据或 None（如果不存在）。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None:
                return None
            if not persist:
                self._runtime_active_id = acc.id
                return acc
            self._runtime_active_id = None
            changed = registry.active_account_id != acc.id
            registry.active_account_id = acc.id
            now = datetime.now(UTC).isoformat()
            acc.last_used = now
            if changed:
                _atomic_write_json(self._registry_path, registry.to_dict())
            return acc

    def save_account(
        self,
        name: str,
        email: str | None,
        storage_state: dict[str, object],
        account_id: str | None = None,
        auth_user: str = "0",
        cookie_id: str | None = None,
        tier: str = "Free",
        enabled: bool = True,
        group: str = "default",
        notes: str = "",
        *,
        tier_checked_at: float | None = None,
        sync_checked_at: float | None = None,
        on_tier_reconcile: Callable[..., None] | None = None,
    ) -> AccountMeta:
        """保存新账号。"""
        with self._lock:
            registry = self._load_registry_locked()
            now = datetime.now(UTC).isoformat()
            created_at = now
            saved_tier = normalize_benefit_tier(tier)
            confirmed = (
                tier in BENEFIT_TIER_TO_NAME.values()
                and tier_checked_at is not None
                and math.isfinite(tier_checked_at)
                and tier_checked_at >= 0
            )
            if not confirmed:
                tier_checked_at = None
            resolved_enabled = enabled
            resolved_group = group or "default"
            resolved_notes = notes

            existing = self._find_registered_account(registry, account_id) if account_id is not None else None
            if account_id is None and email:
                target_email = email.strip().lower()
                for acc in registry.accounts.values():
                    if (acc.email or "").strip().lower() != target_email:
                        continue
                    if acc.auth_user == auth_user:
                        existing = acc
                        break
                    if existing is None:
                        existing = acc

            incoming_sync = min(
                (t for t in (tier_checked_at, sync_checked_at) if t is not None), default=None
            )
            if existing is not None:
                account_id = existing.id
                created_at = existing.created_at
                previous = existing.tier_checked_at
                # Batch time can reject stale credentials but never confirm a tier.
                checked = tier_checked_at if tier_checked_at is not None else sync_checked_at
                if previous is not None and checked is not None and checked < previous:
                    return existing
                saved_tier = resolved_tier(existing.tier, saved_tier)
                if tier_checked_at is None and (previous is not None or saved_tier == "Free"):
                    saved_tier, tier_checked_at = existing.tier, previous
                if resolved_group == "default" and existing.group:
                    resolved_group = existing.group
                if not resolved_notes and existing.notes:
                    resolved_notes = existing.notes
                if not existing.enabled and enabled is True:
                    resolved_enabled = existing.enabled
            elif account_id is None:
                account_id = _generate_account_id()

            account_dir = _safe_account_dir(self._accounts_dir, account_id)
            safe_id = account_dir.name
            existing_meta = registry.accounts.get(safe_id)
            meta = AccountMeta(
                id=safe_id,
                name=name,
                email=email,
                created_at=created_at,
                last_used=now,
                auth_user=auth_user,
                cookie_id=cookie_id or (existing_meta.cookie_id if existing_meta else None),
                tier=saved_tier,
                tier_checked_at=tier_checked_at,
                last_rotated_at=time.time(),
                enabled=resolved_enabled,
                group=resolved_group,
                notes=resolved_notes,
            )
            account_dir.mkdir(parents=True, exist_ok=True)
            snapshot = replace(registry, accounts={k: replace(v) for k, v in registry.accounts.items()})
            snapshot.accounts[safe_id] = meta
            if snapshot.active_account_id is None:
                snapshot.active_account_id = safe_id
            auth_path, meta_path = account_dir / "auth.json", account_dir / "meta.json"
            originals = {p: _snapshot_file(p) for p in (auth_path, meta_path)}
            written: set[Path] = set()
            with contextlib.ExitStack() as rollback:
                # Sibling synchronization can replace additional credential files.
                def write(path: Path, data: object) -> None:
                    if path not in originals:
                        originals[path] = _snapshot_file(path)
                    _atomic_write_json(path, data)
                    if path not in written:
                        rollback.callback(_restore_file, path, originals[path])
                        written.add(path)

                write(auth_path, storage_state)
                write(meta_path, meta.to_dict())
                self._sync_sibling_cookies_locked(
                    snapshot, preferred_account_id=safe_id, sync_checked_at=incoming_sync, write=write
                )
                _atomic_write_json(self._registry_path, snapshot.to_dict())
                rollback.pop_all()
            registry.accounts[safe_id] = meta
            registry.active_account_id = snapshot.active_account_id
            for aid, staged in snapshot.accounts.items():
                registry.accounts[aid].last_rotated_at = staged.last_rotated_at
        if confirmed and on_tier_reconcile is not None:
            prior = existing.tier if existing else saved_tier
            on_tier_reconcile(safe_id, prior, saved_tier, checked_at=tier_checked_at)
        return meta

    def delete_account(self, account_id: str) -> bool:
        """删除账号，返回是否成功。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None:
                return False
            safe_id = acc.id
            # 删除目录
            account_dir = _safe_account_dir(self._accounts_dir, safe_id)
            if account_dir.is_dir():
                shutil.rmtree(account_dir, ignore_errors=True)
            # 从注册表移除
            del registry.accounts[safe_id]
            if self._runtime_active_id == safe_id:
                self._runtime_active_id = None
            if registry.active_account_id == safe_id:
                registry.active_account_id = next(
                    (a.id for a in registry.accounts.values() if a.enabled),
                    next(iter(registry.accounts), None),
                )
            _atomic_write_json(self._registry_path, registry.to_dict())
            return True

    def update_account(self, account_id: str, name: str) -> AccountMeta | None:
        """更新账号名称。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None:
                return None
            acc.name = name
            self._write_existing_meta(acc)
            _atomic_write_json(self._registry_path, registry.to_dict())
            return acc

    def update_account_email(self, account_id: str, email: str) -> bool:
        """更新账号的登录邮箱，并持久化 meta.json 与 registry.json。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None or acc.email == email:
                return False
            acc.email = email
            self._write_existing_meta(acc)
            _atomic_write_json(self._registry_path, registry.to_dict())
            return True

    def reconcile_account_tier(
        self, account_id: str, confirmed_tier: str | None, *,
        expected_cookie_id: str | None = None, expected_auth_user: str | None = None,
        checked_at: float | None = None,
    ) -> tuple[str, str] | None:
        """Return the committed (old, new) pair for notification outside the lock."""
        if confirmed_tier not in BENEFIT_TIER_TO_NAME.values():
            return None
        stamp = time.time() if checked_at is None else checked_at
        if not math.isfinite(stamp) or stamp < 0:
            return None
        with self._lock:
            registry = self._load_registry_locked()
            acc = registry.accounts.get(account_id)
            if acc is None:
                return None
            if expected_cookie_id is not None and (acc.cookie_id or "") != expected_cookie_id:
                return None
            if expected_auth_user is not None and (acc.auth_user or "0") != expected_auth_user:
                return None
            if acc.tier_checked_at is not None and stamp < acc.tier_checked_at:
                return None
            old = acc.tier
            new = resolved_tier(old, confirmed_tier)
            self._commit_tier_locked(registry, acc, new, stamp)
            return old, new

    def _commit_tier_locked(
        self, registry: Registry, acc: AccountMeta, tier: str, checked_at: float | None,
    ) -> None:
        # Write the recovery copy first. A restart can merge it by timestamp.
        meta_path = _safe_account_dir(self._accounts_dir, acc.id) / "meta.json"
        updated = replace(acc, tier=tier, tier_checked_at=checked_at)
        snapshot = replace(registry, accounts={**registry.accounts, acc.id: updated})
        _atomic_write_json(meta_path, updated.to_dict())
        try:
            _atomic_write_json(self._registry_path, snapshot.to_dict())
        except Exception:
            _atomic_write_json(meta_path, acc.to_dict())
            raise
        acc.tier, acc.tier_checked_at = tier, checked_at

    def update_account_tier(
        self, account_id: str, tier: str, checked_at: float | None = None
    ) -> bool:
        """Legacy explicit tier edit. Return whether the label changed."""
        with self._lock:
            registry = self._load_registry_locked()
            acc = registry.accounts.get(account_id)
            if acc is None:
                return False
            if checked_at is not None and acc.tier_checked_at is not None and checked_at < acc.tier_checked_at:
                return False
            clean = normalize_benefit_tier(tier)
            changed = acc.tier != clean
            self._commit_tier_locked(registry, acc, clean, acc.tier_checked_at if checked_at is None else checked_at)
            return changed

    def _sync_sibling_cookies_locked(
        self, registry: Registry, preferred_account_id: str | None = None,
        *, sync_checked_at: float | None = None,
        write: Callable[[Path, object], None] | None = None,
    ) -> bool:
        """同步共享同一浏览器会话 (SAPISID / SID) 的多登兄弟账号 (u/0..u/N) 的滚动 Cookie。"""
        from aistudio_api.infrastructure.account.cookie_parser import (
            ROTATING_SESSION_COOKIE_NAMES,
            compute_session_anchor,
            load_cookies_from_auth_file,
        )

        write = write or _atomic_write_json
        preferred_anchor = ""
        sync_limit: float | None = sync_checked_at
        if preferred_account_id is not None:
            preferred_path = _safe_account_dir(self._accounts_dir, preferred_account_id) / "auth.json"
            preferred_anchor = compute_session_anchor(load_cookies_from_auth_file(preferred_path))
        groups: dict[
            tuple[str, str | None], list[tuple[AccountMeta, Path, dict[str, str]]]
        ] = {}
        for acc_id, acc in registry.accounts.items():
            try:
                auth_path = _safe_account_dir(self._accounts_dir, acc_id) / "auth.json"
            except ValueError:
                continue
            if not auth_path.is_file():
                continue
            cdict = load_cookies_from_auth_file(auth_path)
            if not cdict:
                continue
            anchor = compute_session_anchor(cdict)
            if not anchor:
                continue
            # None denotes cross-generation sync, distinct from a missing cookie ID.
            newer = acc.tier_checked_at is not None and (
                sync_limit is None or acc.tier_checked_at > sync_limit
            )
            generation: str | None = acc.cookie_id or ""
            if anchor == preferred_anchor and (acc_id == preferred_account_id or not newer):
                generation = None
            groups.setdefault((anchor, generation), []).append((acc, auth_path, cdict))

        meta_changed = False
        for group in groups.values():
            if len(group) <= 1:
                continue
            # 按是否存在 __Secure-1PSIDTS 以及最近轮换时间排序（最旧在前，最新在后，后者覆盖前者）
            group.sort(
                key=lambda item: (
                    # 手动导入的快照优先于继承的旧轮换时间，不能被兄弟账号回滚。
                    item[0].id == preferred_account_id,
                    1
                    if (
                        item[2].get("__Secure-1PSIDTS")
                        or item[2].get("__Secure-3PSIDTS")
                    )
                    else 0,
                    item[0].last_rotated_at or 0.0,
                    item[0].last_used or "",
                )
            )
            best_cookies: dict[str, str] = {}
            max_rotated = 0.0
            for acc, _, cdict in group:
                for k, v in cdict.items():
                    if v:
                        best_cookies[k] = v
                if acc.last_rotated_at and acc.last_rotated_at > max_rotated:
                    max_rotated = acc.last_rotated_at

            for acc, auth_path, cdict in group:
                merged = dict(cdict)
                updated = False
                for k, v in best_cookies.items():
                    if (
                        k not in merged or k in ROTATING_SESSION_COOKIE_NAMES
                    ) and merged.get(k) != v:
                        merged[k] = v
                        updated = True
                if updated:
                    from aistudio_api.infrastructure.account.cookie_parser import (
                        merge_cookie_records,
                    )

                    payload = merge_cookie_records(auth_path, merged)
                    write(auth_path, payload)
                if max_rotated > 0 and acc.last_rotated_at != max_rotated:
                    acc.last_rotated_at = max_rotated
                    meta_path = auth_path.parent / "meta.json"
                    if meta_path.exists():
                        write(meta_path, acc.to_dict())
                    meta_changed = True
        return meta_changed

    def update_account_cookies(
        self,
        account_id: str | None = None,
        *,
        auth_file: str | Path | None = None,
        new_cookies: dict[str, str],
        rotated_at: float | None = None,
        expected_cookie_id: str | None = None,
    ) -> list[str]:
        """将更新后的 Cookie 写回目标账号及其同源多登兄弟账号 (u/0..u/N) 的 auth.json。"""
        from aistudio_api.infrastructure.account.cookie_parser import (
            compute_session_anchor,
            load_cookies_from_auth_file,
            valid_cookie_update,
        )

        new_cookies = {k: v for k, v in new_cookies.items() if valid_cookie_update(k, v)}
        if not new_cookies:
            return []

        with self._lock:
            registry = self._load_registry_locked()
            target_id = account_id
            if not target_id and auth_file:
                try:
                    p = Path(auth_file).resolve()
                    cand_id = p.parent.name
                    if cand_id in registry.accounts:
                        target_id = cand_id
                    elif p.is_file():
                        with self._cookie_locks.setdefault(p, threading.Lock()):
                            if expected_cookie_id is not None:
                                from aistudio_api.infrastructure.account.cookie_parser import (
                                    get_cookie_id_from_meta,
                                )

                                if get_cookie_id_from_meta(p) != expected_cookie_id:
                                    return []
                            cur = load_cookies_from_auth_file(p)
                            merged = {**cur, **{k: v for k, v in new_cookies.items() if v}}
                            if merged != cur:
                                from aistudio_api.infrastructure.account.cookie_parser import (
                                    merge_cookie_records,
                                )

                                _atomic_write_json(p, merge_cookie_records(p, merged))
                            return []
                except Exception:
                    pass

            target_acc = registry.accounts.get(target_id) if target_id else None
            target_cid = target_acc.cookie_id if target_acc else None
            if expected_cookie_id is not None and (
                target_acc is None or (target_cid or "") != expected_cookie_id
            ):
                return []
            anchor = compute_session_anchor(new_cookies)
            if not anchor and target_acc:
                t_path = _safe_account_dir(self._accounts_dir, target_acc.id) / "auth.json"
                if t_path.is_file():
                    anchor = compute_session_anchor(load_cookies_from_auth_file(t_path))

            updated_ids: list[str] = []
            meta_changed = False

            for acc_id, acc in registry.accounts.items():
                try:
                    apath = _safe_account_dir(self._accounts_dir, acc_id) / "auth.json"
                except ValueError:
                    continue
                if not apath.is_file():
                    continue
                with self._cookie_locks.setdefault(apath, threading.Lock()):
                    cur_cookies = load_cookies_from_auth_file(apath)
                    cur_anchor = compute_session_anchor(cur_cookies)

                    is_target = bool(target_id and acc_id == target_id)
                    is_same_cid = bool(target_cid and acc.cookie_id == target_cid)
                    is_same_anchor = bool(anchor and cur_anchor == anchor)
                    if not (is_target or is_same_cid or is_same_anchor):
                        continue
                    # 带代际的异步回写仅同步同一导入批次，不能覆盖单独重导的兄弟账号。
                    if (
                        expected_cookie_id is not None
                        and (acc.cookie_id or "") != expected_cookie_id
                    ):
                        continue

                    merged = dict(cur_cookies)
                    cookie_changed = False
                    for k, v in new_cookies.items():
                        if v and merged.get(k) != v:
                            merged[k] = v
                            cookie_changed = True

                    if cookie_changed:
                        from aistudio_api.infrastructure.account.cookie_parser import (
                            merge_cookie_records,
                        )

                        _atomic_write_json(apath, merge_cookie_records(apath, merged))
                        updated_ids.append(acc_id)

                    if rotated_at is not None and acc.last_rotated_at != rotated_at:
                        acc.last_rotated_at = rotated_at
                        meta_path = apath.parent / "meta.json"
                        if meta_path.exists():
                            _atomic_write_json(meta_path, acc.to_dict())
                        meta_changed = True

            if meta_changed:
                _atomic_write_json(self._registry_path, registry.to_dict())
            return updated_ids

    def get_auth_path(self, account_id: str) -> Path | None:
        """获取指定账号的 auth.json 路径。"""
        return self.get_auth_path_optional(account_id, require_exists=True)

    def get_auth_path_optional(
        self, account_id: str, *, require_exists: bool = False
    ) -> Path | None:
        """获取指定账号的 auth.json 路径，可选是否要求文件已存在。"""
        registry = self._load_registry()
        acc = self._find_registered_account(registry, account_id)
        if acc is None:
            return None
        path = _safe_account_dir(self._accounts_dir, acc.id) / "auth.json"
        if require_exists and not path.exists():
            return None
        return path

    def toggle_account_enabled(
        self, account_id: str, enabled: bool | None = None
    ) -> AccountMeta | None:
        """切换账号的启用/禁用状态。若未指定 enabled 则取反。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None:
                return None
            acc.enabled = not acc.enabled if enabled is None else bool(enabled)
            self._write_existing_meta(acc)
            _atomic_write_json(self._registry_path, registry.to_dict())
            return acc

    def update_account_group(self, account_id: str, group: str) -> AccountMeta | None:
        """更新账号所属业务分组。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None:
                return None
            clean_group = str(group or "default").strip() or "default"
            acc.group = clean_group
            self._write_existing_meta(acc)
            _atomic_write_json(self._registry_path, registry.to_dict())
            return acc

    def update_account_notes(self, account_id: str, notes: str) -> AccountMeta | None:
        """更新账号运维备注信息。"""
        with self._lock:
            registry = self._load_registry_locked()
            acc = self._find_registered_account(registry, account_id)
            if acc is None:
                return None
            acc.notes = str(notes or "")
            self._write_existing_meta(acc)
            _atomic_write_json(self._registry_path, registry.to_dict())
            return acc

    def list_groups(self) -> list[str]:
        """获取当前所有账号中存在的不重复分组列表。"""
        registry = self._load_registry()
        groups = {acc.group for acc in registry.accounts.values() if acc.group}
        if "default" not in groups:
            groups.add("default")
        return sorted(groups)

    def batch_toggle_group(self, group: str, enabled: bool) -> list[AccountMeta]:
        """按分组批量启用或禁用账号。"""
        with self._lock:
            registry = self._load_registry_locked()
            modified: list[AccountMeta] = []
            for acc in registry.accounts.values():
                if acc.group == group:
                    acc.enabled = enabled
                    self._write_existing_meta(acc)
                    modified.append(acc)
            if modified:
                _atomic_write_json(self._registry_path, registry.to_dict())
            return modified

    # ─── 预设方案 (Presets) 管理 ───
    def _ensure_default_presets(self) -> None:
        if self._presets_path.exists():
            return
        defaults = {p.id: p for p in _load_system_presets_from_config()}
        if defaults:
            self._save_presets(defaults)

    def _read_presets(
        self, system_presets: list[AccountPreset]
    ) -> dict[str, AccountPreset]:
        raw = json.loads(self._presets_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Invalid presets")
        presets = {
            pid: AccountPreset.from_dict(data)
            for pid, data in raw.items()
            if isinstance(data, dict)
        }
        for preset in system_presets:
            if preset.id not in presets or presets[preset.id].is_system:
                presets[preset.id] = preset
        return presets

    def _load_presets(self) -> dict[str, AccountPreset]:
        with self._lock:
            if self._presets is not None:
                return self._presets
            sys_presets = _load_system_presets_from_config()
            if not self._presets_path.exists():
                defaults = {p.id: p for p in sys_presets}
                if defaults:
                    _atomic_write_json(self._presets_path, {k: v.to_dict() for k, v in defaults.items()})
                self._presets = defaults
                return self._presets
            try:
                self._presets = self._read_presets(sys_presets)
            except Exception:
                self._presets = {p.id: p for p in sys_presets}
            return self._presets

    def _save_presets(self, presets: dict[str, AccountPreset]) -> None:
        with self._lock:
            self._presets = presets
            payload = {pid: p.to_dict() for pid, p in presets.items()}
            _atomic_write_json(self._presets_path, payload)

    def list_presets(self) -> list[AccountPreset]:
        """列出所有预设方案。"""
        presets = self._load_presets()
        return list(presets.values())

    def get_preset(self, preset_id: str) -> AccountPreset | None:
        """获取单个预设方案。"""
        presets = self._load_presets()
        return presets.get(preset_id)

    def save_preset(self, preset: AccountPreset) -> AccountPreset:
        """创建或更新预设方案。"""
        presets = self._load_presets()
        now = datetime.now(UTC).isoformat()
        if not preset.created_at:
            preset.created_at = now
        preset.updated_at = now
        presets[preset.id] = preset
        self._save_presets(presets)
        return preset

    def delete_preset(self, preset_id: str) -> bool:
        """删除自定义预设方案（内置方案不可删除）。"""
        presets = self._load_presets()
        if preset_id not in presets:
            return False
        if presets[preset_id].is_system:
            raise ValueError("系统内置预设不允许删除")
        del presets[preset_id]
        self._save_presets(presets)
        return True

    def create_snapshot_preset(self, name: str, description: str = "") -> AccountPreset:
        """保存当前所有已启用账号的 ID 列表为预设方案。"""
        import secrets

        registry = self._load_registry()
        active_ids = [acc.id for acc in registry.accounts.values() if acc.enabled]
        now = datetime.now(UTC).isoformat()
        pid = f"preset_{secrets.token_hex(4)}"
        preset = AccountPreset(
            id=pid,
            name=name.strip() or "自定义快照方案",
            description=description.strip(),
            action="snapshot",
            account_ids=active_ids,
            is_system=False,
            created_at=now,
            updated_at=now,
        )
        return self.save_preset(preset)

    def apply_preset(
        self, preset_id: str
    ) -> tuple[AccountPreset, list[str], list[str]]:
        """应用预设：根据规则或快照批量更新账号 enabled 状态。"""
        preset = self.get_preset(preset_id)
        if preset is None:
            raise ValueError(f"预设方案不存在: {preset_id}")

        with self._lock:
            registry = self._load_registry_locked()
            enabled_ids: list[str] = []
            disabled_ids: list[str] = []

            for acc in registry.accounts.values():
                should_enable = False
                if preset.action == "enable_all":
                    should_enable = True
                elif preset.action == "disable_all":
                    should_enable = False
                elif preset.action == "snapshot":
                    should_enable = acc.id in preset.account_ids
                elif preset.action == "filter_tier":
                    should_enable = acc.tier in preset.target_tiers
                elif preset.action == "filter_group":
                    should_enable = acc.group in preset.target_groups
                else:
                    should_enable = acc.id in preset.account_ids

                acc.enabled = should_enable
                self._write_existing_meta(acc)

                if should_enable:
                    enabled_ids.append(acc.id)
                else:
                    disabled_ids.append(acc.id)

            # 如果当前活跃账号被禁用了，清除活跃标记以便重新择优激活
            if registry.active_account_id in disabled_ids:
                registry.active_account_id = None

            _atomic_write_json(self._registry_path, registry.to_dict())
            return preset, enabled_ids, disabled_ids
