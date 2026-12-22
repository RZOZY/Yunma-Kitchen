"""One-click painless VPS migration archive export/import (Altare -> GitHub Student VPS)."""

from __future__ import annotations

import io
import json
import shutil
import tarfile
import tempfile
import time
from pathlib import Path, PureWindowsPath
from typing import Any

from .db import ZyStore, get_data_dir
from .token_crypto import get_portal_secret

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MIGRATION_FORMAT = "yunma-kitchen-migration-v1"
_SUPPORTED_FORMATS = (_MIGRATION_FORMAT, "egg-relay-zy-migration-v1")


def export_migration_tar_bytes(store: ZyStore) -> bytes:
    """Create a consistent, self-contained .tar.gz containing all persistent Yunma-Kitchen state."""
    data_dir = get_data_dir()
    buf = io.BytesIO()

    with tempfile.TemporaryDirectory(prefix="egg_mig_") as tmp:
        stage = Path(tmp)
        # 1. Online consistent SQLite hot backup
        db_dst = stage / "gateway" / "egg_relay.db"
        store.hot_backup(db_dst)

        # 2. Portal secret & gateway cache metadata (ensure master key file is materialized)
        get_portal_secret()
        portal_sec = data_dir / "gateway" / ".portal_secret"
        if portal_sec.is_file():
            shutil.copy2(portal_sec, stage / "gateway" / ".portal_secret")

        # 3. Upstream aistudio-api data (Google account cookies, config.yaml, rotator state)
        for src_candidate in (data_dir / "aistudio", _REPO_ROOT / "aistudio-api" / "data"):
            if src_candidate.is_dir():
                dst_ai = stage / "aistudio"
                if not dst_ai.exists():
                    shutil.copytree(
                        src_candidate,
                        dst_ai,
                        ignore=shutil.ignore_patterns("*.log", "*.tmp", "__pycache__"),
                    )

        # 4. Mihomo local subscription config & controller secret
        mi_src = data_dir / "mihomo"
        if mi_src.is_dir():
            shutil.copytree(
                mi_src,
                stage / "mihomo",
                ignore=shutil.ignore_patterns("*.log", "*.tmp", "cache.db"),
            )

        # 5. Migration manifest
        manifest = {
            "format": _MIGRATION_FORMAT,
            "created_at": time.time(),
            "created_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "includes": ["gateway/egg_relay.db", "aistudio/", "mihomo/"],
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for item in sorted(stage.rglob("*")):
                if item.is_file():
                    arcname = item.relative_to(stage).as_posix()
                    tf.add(item, arcname=arcname, recursive=False)

    return buf.getvalue()


def _restore_target(root: Path, rel: Path) -> Path:
    target = root
    for component in ("", *rel.parts):
        target = target / component
        if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
            raise ValueError("备份恢复路径不能包含链接")
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("备份恢复路径越界")
    return target


def _install_file(source: Path, root: Path, rel: Path) -> None:
    target = _restore_target(root, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    try:
        with tmp, source.open("rb") as src:
            shutil.copyfileobj(src, tmp)
        Path(tmp.name).replace(target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def import_migration_tar_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Validate and stage the entire archive before replacing individual files."""
    data_dir = get_data_dir()
    mirror = _REPO_ROOT / "aistudio-api" / "data"
    pending: list[tuple[Path, Path]] = []
    seen: set[str] = set()
    manifest_validated = False
    total = 0
    with tempfile.TemporaryDirectory(prefix="egg_restore_") as tmp:
        with tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r|gz") as tf:
            for i, member in enumerate(tf):
                total += member.size
                if i >= 20000 or member.size < 0 or total > 2 * 1024**3:
                    raise ValueError("备份文件数量或解压大小超限")
                name = member.name
                rel = Path(name)
                key = rel.as_posix().casefold()
                if (
                    not rel.parts or rel.anchor or "\\" in name or ":" in name
                    or any(part == ".." or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                           for part in rel.parts)
                    or key in seen or not (member.isdir() or member.isfile())
                    or (rel.as_posix() != "manifest.json" and rel.parts[0] not in {"gateway", "aistudio", "mihomo"})
                    or (member.isfile() and len(rel.parts) < 2 and name != "manifest.json")
                ):
                    raise ValueError(f"非法归档路径，已拒绝导入: {name}")
                seen.add(key)
                if member.isdir():
                    continue
                if rel.as_posix() == "manifest.json":
                    if member.size > 1024 * 1024:
                        raise ValueError("备份清单过大")
                    src = tf.extractfile(member)
                    if src is None:
                        raise ValueError("无法读取备份清单")
                    with src:
                        manifest = json.load(src)
                    if not isinstance(manifest, dict) or manifest.get("format") not in _SUPPORTED_FORMATS:
                        raise ValueError("不支持的备份格式")
                    manifest_validated = True
                    continue
                _restore_target(data_dir, rel)
                if rel.parts[0] == "aistudio":
                    _restore_target(mirror, Path(*rel.parts[1:]))
                src = tf.extractfile(member)
                if src is None:
                    raise ValueError("无法读取备份文件")
                staged = Path(tmp) / str(i)
                with src, staged.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                pending.append((staged, rel))

        if not manifest_validated:
            raise ValueError("缺少备份清单 manifest.json")
        for staged, rel in pending:
            _install_file(staged, data_dir, rel)
            if rel.parts[0] == "aistudio":
                _install_file(staged, mirror, Path(*rel.parts[1:]))

    return {"ok": True, "extracted_files": len(pending), "files": [r.as_posix() for _, r in pending[:50]]}
